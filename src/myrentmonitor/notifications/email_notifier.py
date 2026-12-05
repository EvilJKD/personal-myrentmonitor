"""Email HTML alert formatting and SMTP STARTTLS delivery."""

from __future__ import annotations

import html
import json
import logging
import smtplib
from email.message import EmailMessage

from myrentmonitor.config import Settings
from myrentmonitor.models import AIEvaluation, Listing, TransitInfo

logger = logging.getLogger(__name__)

_PROPERTY_TYPE_LABELS = {
    "room": "Habitación",
    "studio": "Estudio",
    "1br": "1 habitación",
    "2br": "2 habitaciones",
    "other": "Vivienda",
}


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(item) for item in data if item]
    except (ValueError, TypeError):
        pass
    return []


def format_email_html(
    listing: Listing,
    evaluation: AIEvaluation | None,
    transit: TransitInfo | None,
    alert_type: str,
    price_drop_pct: float | None = None,
) -> tuple[str, str]:
    """Return `(subject, html_body)` for a rental opportunity email alert."""
    esc = html.escape
    price_fmt = f"{listing.price:,.0f}".replace(",", ".")

    if alert_type == "price_drop":
        drop_tag = f"-{price_drop_pct:.1f}% " if price_drop_pct is not None else ""
        subject = f"[MyRentMonitor] Bajada {drop_tag}en {listing.zone}: {price_fmt} €/mes - {listing.title}"
        banner_bg = "#0f766e"
        banner_title = (
            f"📉 ¡Bajada de precio ({drop_tag.strip()})!"
            if drop_tag
            else "📉 ¡Bajada de precio detectada!"
        )
    else:
        score_tag = f" ({evaluation.opportunity_score}/100)" if evaluation is not None else ""
        subject = f"[MyRentMonitor] Oportunidad{score_tag} en {listing.zone}: {price_fmt} €/mes"
        banner_bg = "#1d4ed8"
        banner_title = "🏠 Nueva oportunidad de alquiler en Madrid"

    ppsqm = listing.price_per_sqm
    if ppsqm is None and listing.size_sqm and listing.size_sqm > 0:
        ppsqm = listing.price / listing.size_sqm

    prop_label = _PROPERTY_TYPE_LABELS.get(listing.property_type, listing.property_type)
    location = listing.zone
    if listing.municipality and listing.municipality.lower() != listing.zone.lower():
        location = f"{listing.zone} ({listing.municipality})"

    size_text = f"{listing.size_sqm:.0f} m²" if listing.size_sqm is not None else "N/D"
    ppsqm_text = f"{ppsqm:.1f} €/m²" if ppsqm is not None else "N/D"
    score_text = f"{evaluation.opportunity_score}/100" if evaluation is not None else "N/D"
    transit_text = f"{transit.transit_score}/100" if transit is not None else "N/D"

    price_vs_zone_html = ""
    if evaluation is not None and evaluation.price_vs_zone_pct is not None:
        pct = evaluation.price_vs_zone_pct
        sign = "+" if pct > 0 else ""
        color = "#15803d" if pct < 0 else "#b91c1c"
        price_vs_zone_html = (
            f'<p style="margin:8px 0 0;font-size:14px;color:{color};">'
            f"<strong>Frente a la media de {esc(listing.zone)}:</strong> {sign}{pct:.1f}%</p>"
        )

    transit_section = ""
    if transit is not None:
        transit_items: list[str] = []
        if transit.nearest_metro_name:
            dist = (
                f" ({transit.nearest_metro_distance_m:.0f} m)"
                if transit.nearest_metro_distance_m is not None
                else ""
            )
            lines = f" [{esc(transit.nearest_metro_lines)}]" if transit.nearest_metro_lines else ""
            transit_items.append(f"<li><strong>Metro:</strong> {esc(transit.nearest_metro_name)}{lines}{dist}</li>")
        if transit.nearest_cercanias_name:
            dist = (
                f" ({transit.nearest_cercanias_distance_m:.0f} m)"
                if transit.nearest_cercanias_distance_m is not None
                else ""
            )
            transit_items.append(f"<li><strong>Cercanías:</strong> {esc(transit.nearest_cercanias_name)}{dist}</li>")
        bus_dist = (
            f" (más cercana a {transit.nearest_bus_distance_m:.0f} m)"
            if transit.nearest_bus_distance_m is not None
            else ""
        )
        transit_items.append(
            f"<li><strong>Autobús:</strong> {transit.bus_stops_within_300m} parada(s) en 300 m{bus_dist}</li>"
        )
        transit_section = (
            '<div style="margin-top:16px;padding:12px 16px;background:#f8fafc;border-radius:8px;border:1px solid #e2e8f0;">'
            f'<h3 style="margin:0 0 8px;font-size:15px;color:#0f172a;">🚇 Transporte público ({transit.transit_score}/100)</h3>'
            f'<ul style="margin:0;padding-left:18px;font-size:14px;color:#334155;">{"".join(transit_items)}</ul>'
            "</div>"
        )

    eval_section = ""
    if evaluation is not None:
        badges: list[str] = []
        if evaluation.is_seasonal:
            badges.append("Alquiler de temporada")
        if evaluation.utilities_included is True:
            badges.append("Gastos incluidos")
        elif evaluation.utilities_included is False:
            badges.append("Gastos aparte")
        if evaluation.agency_fee_mentioned is True:
            badges.append("Comisión de agencia")
        elif evaluation.agency_fee_mentioned is False:
            badges.append("Sin comisión de agencia")

        badges_html = ""
        if badges:
            spans = " ".join(
                f'<span style="display:inline-block;margin:2px 4px 2px 0;padding:3px 8px;border-radius:999px;'
                f'background:#e2e8f0;color:#1e293b;font-size:12px;">{esc(b)}</span>'
                for b in badges
            )
            badges_html = f'<div style="margin:8px 0;">{spans}</div>'

        pros = _parse_json_list(evaluation.pros)
        cons = _parse_json_list(evaluation.cons)

        pros_html = ""
        if pros:
            items = "".join(f"<li>{esc(p)}</li>" for p in pros)
            pros_html = (
                '<p style="margin:10px 0 4px;font-size:13px;font-weight:600;color:#15803d;">✅ Puntos fuertes</p>'
                f'<ul style="margin:0;padding-left:18px;font-size:14px;color:#334155;">{items}</ul>'
            )

        cons_html = ""
        if cons:
            items = "".join(f"<li>{esc(c)}</li>" for c in cons)
            cons_html = (
                '<p style="margin:10px 0 4px;font-size:13px;font-weight:600;color:#b45309;">⚠️ Puntos a revisar</p>'
                f'<ul style="margin:0;padding-left:18px;font-size:14px;color:#334155;">{items}</ul>'
            )

        summary_html = (
            f'<p style="margin:8px 0 0;font-size:14px;color:#1e293b;">{esc(evaluation.summary)}</p>'
            if evaluation.summary
            else ""
        )

        eval_section = (
            '<div style="margin-top:16px;padding:12px 16px;background:#f8fafc;border-radius:8px;border:1px solid #e2e8f0;">'
            f'<h3 style="margin:0 0 6px;font-size:15px;color:#0f172a;">🤖 Valoración IA ({evaluation.opportunity_score}/100)</h3>'
            f"{badges_html}{summary_html}{pros_html}{cons_html}"
            "</div>"
        )

    cta_html = ""
    if listing.url:
        cta_html = (
            '<div style="margin-top:20px;text-align:center;">'
            f'<a href="{esc(listing.url, quote=True)}" '
            'style="display:inline-block;padding:12px 24px;background:#1d4ed8;color:#ffffff;'
            'text-decoration:none;border-radius:6px;font-weight:600;font-size:14px;">'
            "Ver anuncio original</a></div>"
        )

    html_body = f"""<!DOCTYPE html>
<html lang="es">
<head><meta charset="utf-8"><title>{esc(subject)}</title></head>
<body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#0f172a;">
  <div style="max-width:620px;margin:0 auto;background:#ffffff;border-radius:10px;overflow:hidden;border:1px solid #e2e8f0;">
    <div style="background:{banner_bg};color:#ffffff;padding:16px 20px;">
      <h1 style="margin:0;font-size:18px;">{esc(banner_title)}</h1>
    </div>
    <div style="padding:20px;">
      <h2 style="margin:0 0 4px;font-size:18px;color:#0f172a;">{esc(listing.title)}</h2>
      <p style="margin:0 0 14px;font-size:14px;color:#475569;">📍 {esc(location)} · {esc(prop_label)}</p>
      <table style="width:100%;border-collapse:collapse;font-size:14px;">
        <tr>
          <td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>Precio</strong><br>{price_fmt} €/mes</td>
          <td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>€/m²</strong><br>{ppsqm_text}</td>
          <td style="padding:8px;border:1px solid #e2e8f0;background:#f8fafc;"><strong>Superficie</strong><br>{size_text}</td>
        </tr>
        <tr>
          <td style="padding:8px;border:1px solid #e2e8f0;"><strong>Nota IA</strong><br>{score_text}</td>
          <td style="padding:8px;border:1px solid #e2e8f0;"><strong>Transporte</strong><br>{transit_text}</td>
          <td style="padding:8px;border:1px solid #e2e8f0;"><strong>Fuente</strong><br>{esc(listing.source)}</td>
        </tr>
      </table>
      {price_vs_zone_html}
      {transit_section}
      {eval_section}
      {cta_html}
    </div>
  </div>
</body>
</html>"""

    return subject, html_body


def send_email(settings: Settings, subject: str, html_body: str) -> bool:
    """Send an HTML email using SMTP with STARTTLS."""
    if not all(
        [
            settings.smtp_host,
            settings.smtp_user,
            settings.smtp_password,
            settings.email_to,
        ]
    ):
        logger.warning("SMTP settings incomplete; skipping email send.")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_user
    msg["To"] = settings.email_to
    msg.set_content(f"{subject}\n\nAbre este mensaje en un cliente compatible con HTML para ver los detalles.")
    msg.add_alternative(html_body, subtype="html")

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.error("Failed to send email notification: %s", exc)
        return False

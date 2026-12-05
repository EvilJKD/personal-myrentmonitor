"""Telegram HTML alert formatting and delivery via Bot API."""

from __future__ import annotations

import html
import json
import logging

import httpx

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


def format_telegram_message(
    listing: Listing,
    evaluation: AIEvaluation | None,
    transit: TransitInfo | None,
    alert_type: str,
    price_drop_pct: float | None = None,
) -> str:
    """Format a Spanish HTML notification message for Telegram."""
    esc = html.escape

    if alert_type == "price_drop":
        drop_label = f" (-{price_drop_pct:.1f}%)" if price_drop_pct is not None else ""
        header = f"📉 <b>¡Bajada de precio{esc(drop_label)}!</b>"
    else:
        header = "🏠 <b>Nueva oportunidad detectada</b>"

    prop_label = _PROPERTY_TYPE_LABELS.get(listing.property_type, listing.property_type)
    location = listing.zone
    if listing.municipality and listing.municipality.lower() != listing.zone.lower():
        location = f"{listing.zone} ({listing.municipality})"

    lines: list[str] = [
        header,
        f"<b>{esc(listing.title)}</b>",
        f"📍 {esc(location)} · {esc(prop_label)}",
    ]

    price_parts = [f"💶 <b>{listing.price:,.0f} €/mes</b>".replace(",", ".")]
    ppsqm = listing.price_per_sqm
    if ppsqm is None and listing.size_sqm and listing.size_sqm > 0:
        ppsqm = listing.price / listing.size_sqm
    if ppsqm is not None:
        price_parts.append(f"{ppsqm:.1f} €/m²")
    if listing.size_sqm is not None:
        price_parts.append(f"{listing.size_sqm:.0f} m²")
    if listing.rooms is not None:
        price_parts.append(f"{listing.rooms} hab.")
    if listing.floor:
        price_parts.append(f"Planta {esc(listing.floor)}")

    lines.append(" · ".join(price_parts))

    if evaluation is not None and evaluation.price_vs_zone_pct is not None:
        pct = evaluation.price_vs_zone_pct
        sign = "+" if pct > 0 else ""
        lines.append(f"📊 Frente a media de zona: <b>{sign}{pct:.1f}%</b>")

    if transit is not None:
        lines.append("")
        lines.append(f"🚇 <b>Transporte público: {transit.transit_score}/100</b>")
        if transit.nearest_metro_name:
            metro_dist = (
                f" ({transit.nearest_metro_distance_m:.0f} m)"
                if transit.nearest_metro_distance_m is not None
                else ""
            )
            metro_lines = (
                f" [{esc(transit.nearest_metro_lines)}]"
                if transit.nearest_metro_lines
                else ""
            )
            lines.append(f"• Metro: {esc(transit.nearest_metro_name)}{metro_lines}{metro_dist}")
        if transit.nearest_cercanias_name:
            cerc_dist = (
                f" ({transit.nearest_cercanias_distance_m:.0f} m)"
                if transit.nearest_cercanias_distance_m is not None
                else ""
            )
            lines.append(f"• Cercanías: {esc(transit.nearest_cercanias_name)}{cerc_dist}")
        if transit.bus_stops_within_300m > 0 or transit.nearest_bus_distance_m is not None:
            bus_dist = (
                f", más cercana a {transit.nearest_bus_distance_m:.0f} m"
                if transit.nearest_bus_distance_m is not None
                else ""
            )
            lines.append(
                f"• Autobús: {transit.bus_stops_within_300m} parada(s) en 300 m{bus_dist}"
            )

    if evaluation is not None:
        lines.append("")
        lines.append(f"🤖 <b>Valoración IA: {evaluation.opportunity_score}/100</b>")

        flags: list[str] = []
        if evaluation.is_seasonal:
            flags.append("⚠️ Temporada")
        if evaluation.utilities_included is True:
            flags.append("💡 Gastos incluidos")
        elif evaluation.utilities_included is False:
            flags.append("💡 Gastos aparte")
        if evaluation.agency_fee_mentioned is True:
            flags.append("🏢 Comisión agencia")
        elif evaluation.agency_fee_mentioned is False:
            flags.append("🤝 Sin comisión")
        if flags:
            lines.append(" · ".join(flags))

        if evaluation.summary:
            lines.append(f"<i>{esc(evaluation.summary)}</i>")

        pros = _parse_json_list(evaluation.pros)
        if pros:
            lines.append("✅ " + " | ".join(esc(p) for p in pros[:3]))

        cons = _parse_json_list(evaluation.cons)
        if cons:
            lines.append("⚠️ " + " | ".join(esc(c) for c in cons[:3]))

    if listing.url:
        lines.append("")
        lines.append(f'🔗 <a href="{esc(listing.url, quote=True)}">Ver anuncio original</a>')

    return "\n".join(lines)


def send_telegram_message(bot_token: str, chat_id: str, html_text: str) -> bool:
    """Send an HTML message via the Telegram Bot API."""
    if not bot_token or not chat_id:
        logger.warning("Telegram bot_token or chat_id not configured; skipping send.")
        return False

    endpoint = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    try:
        response = httpx.post(endpoint, json=payload, timeout=15.0)
        response.raise_for_status()
        data = response.json()
        if data.get("ok") is True:
            return True
        logger.error("Telegram API returned non-ok response: %s", data)
        return False
    except Exception as exc:
        logger.error("Failed to send Telegram message: %s", exc)
        return False

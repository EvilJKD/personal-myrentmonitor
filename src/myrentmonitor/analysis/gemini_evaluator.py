"""Gemini-powered rental opportunity evaluator with deterministic heuristic fallback."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.analysis.trends import compute_price_vs_zone_pct
from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.models import (
    AIEvaluation,
    Listing,
    OpportunityEvaluation,
    TransitInfo,
    utcnow,
)

logger = logging.getLogger(__name__)

HEURISTIC_MODEL_NAME = "heuristic-v1"

SYSTEM_INSTRUCTION = (
    "Eres un experto analista del mercado inmobiliario de alquiler residencial en Madrid "
    "y su área metropolitana. Evalúas anuncios de alquiler para detectar verdaderas "
    "oportunidades y alertar sobre posibles inconvenientes o letra pequeña. "
    "Responde SIEMPRE en español con un JSON válido que siga exactamente el esquema solicitado."
)

_SEASONAL_PATTERNS = (
    r"\balquiler\s+de\s+temporada\b",
    r"\bestancia\s+temporal\b",
    r"\bcontrato\s+temporal\b",
    r"\bcorta\s+estancia\b",
    r"\bmedia\s+estancia\b",
    r"\bmeses\s+sueltos\b",
    r"\bpor\s+meses\b",
    r"\bcurso\s+escolar\b",
    r"\bcurso\s+acad[eé]mico\b",
    r"\bsolo\s+estudiantes\b",
    r"\bpara\s+estudiantes\b",
    r"\btemporada\b",
    r"\bm[aá]ximo\s+(?:de\s+)?(?:[1-9]|1[01])\s+meses\b",
    r"\bestancia\s+de\s+(?:[1-9]|1[01])\s+a\s+(?:[1-9]|1[01])\s+meses\b",
)

_UTILITIES_INCLUDED_PATTERNS = (
    r"\bgastos\s+incluidos\b",
    r"\bsuministros\s+incluidos\b",
    r"\btodo\s+incluido\b",
    r"\b(?:agua|luz|wifi|internet|calefacci[oó]n)[^.,;\n]{0,30}incluid[oa]s?\b",
    r"\bincluye\s+(?:gastos|suministros|agua|luz|wifi|calefacci[oó]n)\b",
)

_UTILITIES_EXCLUDED_PATTERNS = (
    r"\bgastos\s+(?:aparte|no\s+incluidos)\b",
    r"\bsuministros\s+(?:aparte|no\s+incluidos)\b",
    r"\bno\s+incluye\s+(?:gastos|suministros)\b",
)

_AGENCY_FEE_MENTIONED_PATTERNS = (
    r"\bhonorarios\s+de\s+agencia\b",
    r"\bcomisi[oó]n\s+de\s+agencia\b",
    r"\bmes\s+de\s+agencia\b",
    r"\bgastos\s+de\s+gesti[oó]n\b",
    r"\bgesti[oó]n\s+inmobiliaria\b",
    r"\b1\s+mes\s+de\s+honorarios\b",
    r"\bhonorarios\s+inmobiliari[oa]s\b",
)

_NO_AGENCY_FEE_PATTERNS = (
    r"\bsin\s+comisi[oó]n(?:\s+de\s+agencia)?\b",
    r"\bsin\s+honorarios\b",
    r"\bsin\s+gastos\s+de\s+agencia\b",
    r"\bdirecto\s+(?:con\s+)?propietario\b",
    r"\bparticular\s+sin\s+agencia\b",
)

_POSITIVE_FEATURE_PATTERNS = (
    (r"\breci[eé]n\s+reformad[oa]\b|\breformad[oa]\b|\ba\s+estrenar\b", "Vivienda reformada o a estrenar", 4),
    (r"\bexterior\b", "Vivienda exterior", 3),
    (r"\bluminos[oa]\b", "Muy luminoso", 2),
    (r"\bterraza\b|\bbalc[oó]n\b", "Dispone de terraza o balcón", 3),
    (r"\baire\s+acondicionado\b|\bclimatizaci[oó]n\b", "Con aire acondicionado", 2),
)

_NEGATIVE_FEATURE_PATTERNS = (
    (r"\bs[oó]tano\b|\bsemis[oó]tano\b", "Ubicado en sótano o semisótano", 8),
    (r"\bsin\s+ascensor\b", "Edificio sin ascensor", 5),
    (r"\binterior\b", "Vivienda interior", 4),
    (r"\ba\s+reformar\b|\bnecesita\s+reforma\b", "Necesita reforma", 6),
)


class BatchOpportunityItem(OpportunityEvaluation):
    """Single listing evaluation inside a batched Gemini structured response."""

    listing_id: int


class BatchOpportunityResponse(BaseModel):
    """Structured JSON wrapper returned by a batched Gemini evaluation request."""

    items: list[BatchOpportunityItem] = Field(default_factory=list)


def _matches_any(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


def _build_gemini_prompt(
    listing: Listing,
    benchmark: dict[str, Any] | None,
    transit: TransitInfo | None,
    price_vs_zone_pct: float | None,
) -> str:
    """Build the Spanish evaluation prompt for Gemini."""
    lines = [
        "Evalúa el siguiente anuncio de alquiler en Madrid y devuelve una valoración estructurada:",
        "",
        f"- Título: {listing.title}",
        f"- Tipo de inmueble: {listing.property_type}",
        f"- Zona / Barrio: {listing.zone} ({listing.municipality})",
        f"- Precio mensual: {listing.price:.0f} €/mes",
    ]
    if listing.size_sqm is not None:
        ppsqm = listing.price_per_sqm or (listing.price / listing.size_sqm)
        lines.append(f"- Superficie: {listing.size_sqm:.0f} m² ({ppsqm:.1f} €/m²)")
    if listing.rooms is not None:
        lines.append(f"- Habitaciones: {listing.rooms}")
    if listing.bathrooms is not None:
        lines.append(f"- Baños: {listing.bathrooms}")
    if listing.floor:
        lines.append(f"- Planta: {listing.floor}")
    if listing.has_elevator is not None:
        lines.append(f"- Ascensor: {'Sí' if listing.has_elevator else 'No'}")
    if listing.is_furnished is not None:
        lines.append(f"- Amueblado: {'Sí' if listing.is_furnished else 'No'}")

    if benchmark:
        lines.append(
            f"- Referencia de zona ({benchmark.get('zone', listing.zone)} / {listing.property_type}): "
            f"media {benchmark.get('avg_price', 0):.0f} €/mes, "
            f"mediana {benchmark.get('median_price', 0):.0f} €/mes"
        )
    if price_vs_zone_pct is not None:
        sign = "+" if price_vs_zone_pct > 0 else ""
        lines.append(f"- Diferencia de precio frente a la media de la zona: {sign}{price_vs_zone_pct:.1f}%")

    if transit is not None:
        lines.append(f"- Puntuación de transporte público: {transit.transit_score}/100")
        if transit.summary:
            lines.append(f"- Resumen de transporte: {transit.summary}")
    else:
        lines.append("- Transporte público: Sin datos evaluados")

    description = (listing.description or "").strip()
    lines.extend(
        [
            "",
            "Descripción del anuncio:",
            description if description else "(Sin descripción)",
            "",
            "Instrucciones de análisis:",
            "1. `is_seasonal`: true si es alquiler de temporada, estancia temporal, estudiantes o meses sueltos.",
            "2. `utilities_included`: true si incluye gastos (agua, luz, wifi, comunidad), false si indica gastos aparte, null si no se menciona.",
            "3. `agency_fee_mentioned`: true si menciona honorarios/comisión/mes de agencia, false si especifica sin comisión o particular directo, null si no se menciona.",
            "4. `price_vs_zone_pct`: usa el porcentaje calculado si está disponible.",
            "5. `opportunity_score` (0-100): pondera precio frente a la zona, características del piso, transporte público y posibles señales de alerta.",
            "6. `pros`: lista concisa (2-4 puntos en español) de puntos fuertes.",
            "7. `cons`: lista concisa (1-4 puntos en español) de puntos débiles o riesgos.",
            "8. `summary`: veredicto conciso en español (1-2 frases).",
        ]
    )
    return "\n".join(lines)


def evaluate_listing_heuristic(
    listing: Listing,
    benchmark: dict[str, Any] | None = None,
    transit: TransitInfo | None = None,
) -> OpportunityEvaluation:
    """Deterministic fallback evaluator used when Gemini is unavailable or unconfigured."""
    combined_text = f"{listing.title or ''} {listing.description or ''}".strip()
    price_vs_zone_pct = compute_price_vs_zone_pct(listing, benchmark)

    is_seasonal = _matches_any(combined_text, _SEASONAL_PATTERNS)

    utilities_included: bool | None = None
    if _matches_any(combined_text, _UTILITIES_EXCLUDED_PATTERNS):
        utilities_included = False
    elif _matches_any(combined_text, _UTILITIES_INCLUDED_PATTERNS):
        utilities_included = True

    agency_fee_mentioned: bool | None = None
    if _matches_any(combined_text, _NO_AGENCY_FEE_PATTERNS):
        agency_fee_mentioned = False
    elif _matches_any(combined_text, _AGENCY_FEE_MENTIONED_PATTERNS):
        agency_fee_mentioned = True

    score = 55.0
    pros: list[str] = []
    cons: list[str] = []

    if price_vs_zone_pct is not None:
        price_delta = max(-25.0, min(30.0, -price_vs_zone_pct * 1.2))
        score += price_delta
        if price_vs_zone_pct <= -10.0:
            pros.append(f"Precio muy competitivo ({price_vs_zone_pct:.1f}% bajo la media de {listing.zone})")
        elif price_vs_zone_pct < 0:
            pros.append(f"Precio por debajo de la media de {listing.zone} ({price_vs_zone_pct:.1f}%)")
        elif price_vs_zone_pct >= 12.0:
            cons.append(f"Precio por encima de la media de {listing.zone} (+{price_vs_zone_pct:.1f}%)")

    if transit is not None:
        if transit.transit_score >= 80:
            score += 10
            pros.append(f"Excelente conexión de transporte público ({transit.transit_score}/100)")
        elif transit.transit_score >= 60:
            score += 5
            pros.append(f"Buena conexión de transporte público ({transit.transit_score}/100)")
        elif transit.transit_score < 40:
            score -= 8
            cons.append(f"Transporte público limitado ({transit.transit_score}/100)")

    if listing.has_elevator is True:
        score += 4
        pros.append("Dispone de ascensor")
    elif listing.has_elevator is False:
        score -= 5
        cons.append("Sin ascensor")

    if listing.is_furnished is True:
        score += 3
        pros.append("Amueblado y listo para entrar")

    if listing.size_sqm is not None:
        generous_thresholds = {"room": 14, "studio": 35, "1br": 50, "2br": 72, "other": 60}
        tight_thresholds = {"room": 8, "studio": 22, "1br": 32, "2br": 50, "other": 30}
        if listing.size_sqm >= generous_thresholds.get(listing.property_type, 50):
            score += 4
            pros.append(f"Buena superficie ({listing.size_sqm:.0f} m²)")
        elif listing.size_sqm < tight_thresholds.get(listing.property_type, 25):
            score -= 5
            cons.append(f"Superficie reducida ({listing.size_sqm:.0f} m²)")

    for pattern, label, weight in _POSITIVE_FEATURE_PATTERNS:
        if re.search(pattern, combined_text, flags=re.IGNORECASE):
            score += weight
            if label not in pros:
                pros.append(label)

    for pattern, label, weight in _NEGATIVE_FEATURE_PATTERNS:
        if label == "Vivienda interior" and re.search(r"\bexterior\b", combined_text, flags=re.IGNORECASE):
            continue
        if label == "Edificio sin ascensor" and listing.has_elevator is False:
            continue
        if re.search(pattern, combined_text, flags=re.IGNORECASE):
            score -= weight
            if label not in cons:
                cons.append(label)

    if utilities_included is True:
        score += 5
        pros.append("Gastos/suministros incluidos en el precio")
    elif utilities_included is False:
        cons.append("Gastos/suministros no incluidos")

    if agency_fee_mentioned is True:
        score -= 10
        cons.append("Menciona honorarios o comisión de agencia")
    elif agency_fee_mentioned is False:
        score += 4
        pros.append("Sin comisión de agencia / trato directo")

    if is_seasonal:
        score -= 15
        cons.append("Alquiler de temporada / estancia temporal")

    final_score = int(round(max(0.0, min(100.0, score))))

    if final_score >= 80:
        tier = "Excelente oportunidad"
    elif final_score >= 65:
        tier = "Buena oportunidad"
    elif final_score >= 45:
        tier = "Opción en línea con el mercado"
    else:
        tier = "Opción poco atractiva"

    summary_parts = [f"{tier} en {listing.zone} por {listing.price:.0f} €/mes."]
    if price_vs_zone_pct is not None:
        if price_vs_zone_pct < 0:
            summary_parts.append(f"Un {abs(price_vs_zone_pct):.1f}% más barato que la media de la zona.")
        elif price_vs_zone_pct > 0:
            summary_parts.append(f"Un {price_vs_zone_pct:.1f}% por encima de la media de la zona.")
    if is_seasonal:
        summary_parts.append("Atención: parece alquiler de temporada.")
    elif agency_fee_mentioned is True:
        summary_parts.append("Atención: menciona honorarios de agencia.")

    return OpportunityEvaluation(
        opportunity_score=final_score,
        is_seasonal=is_seasonal,
        utilities_included=utilities_included,
        agency_fee_mentioned=agency_fee_mentioned,
        price_vs_zone_pct=price_vs_zone_pct,
        pros=pros[:5],
        cons=cons[:5],
        summary=" ".join(summary_parts),
        model_used=HEURISTIC_MODEL_NAME,
    )


def evaluate_listing_gemini(
    listing: Listing,
    benchmark: dict[str, Any] | None,
    transit: TransitInfo | None,
    settings: Settings,
) -> OpportunityEvaluation:
    """Evaluate a listing using Google Gemini structured JSON output."""
    from google import genai
    from google.genai import types

    price_vs_zone_pct = compute_price_vs_zone_pct(listing, benchmark)
    prompt = _build_gemini_prompt(listing, benchmark, transit, price_vs_zone_pct)

    client = genai.Client(api_key=settings.gemini_api_key)
    response = client.models.generate_content(
        model=settings.gemini_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=OpportunityEvaluation,
            temperature=0.2,
        ),
    )

    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, OpportunityEvaluation):
        evaluation = parsed
    else:
        raw_text = (response.text or "").strip()
        if not raw_text:
            raise ValueError("Gemini returned an empty response")
        evaluation = OpportunityEvaluation.model_validate_json(raw_text)

    if evaluation.price_vs_zone_pct is None and price_vs_zone_pct is not None:
        evaluation.price_vs_zone_pct = price_vs_zone_pct
    evaluation.model_used = settings.gemini_model
    return evaluation


def evaluate_listing(
    listing: Listing,
    benchmark: dict[str, Any] | None,
    transit: TransitInfo | None,
    settings: Settings,
) -> OpportunityEvaluation:
    """Evaluate a listing via Gemini when configured, with automatic heuristic fallback."""
    if settings.gemini_api_key:
        try:
            return evaluate_listing_gemini(listing, benchmark, transit, settings)
        except Exception as exc:
            logger.warning(
                "Gemini evaluation failed for listing %s (%s); falling back to heuristic: %s",
                listing.id,
                listing.external_id,
                exc,
            )

    return evaluate_listing_heuristic(listing, benchmark, transit)


def _build_gemini_batch_prompt(
    items: list[tuple[Listing, dict[str, Any] | None, TransitInfo | None]],
) -> str:
    """Build one compact Spanish prompt to evaluate multiple listings in a single request."""
    lines = [
        f"Evalúa los siguientes {len(items)} anuncios de alquiler en Madrid y devuelve un JSON con la clave `items`.",
        "Incluye exactamente un objeto en `items` por cada `listing_id` proporcionado, conservando el mismo `listing_id`.",
        "",
        "Criterios para cada anuncio:",
        "- `is_seasonal`: true si es alquiler de temporada, estancia temporal, estudiantes o meses sueltos.",
        "- `utilities_included`: true si incluye gastos (agua, luz, wifi, comunidad), false si son aparte, null si no consta.",
        "- `agency_fee_mentioned`: true si menciona honorarios/comisión/mes de agencia, false si dice sin comisión/particular, null si no consta.",
        "- `price_vs_zone_pct`: usa el porcentaje calculado indicado si está disponible.",
        "- `opportunity_score` (0-100): pondera precio frente a zona, características, transporte público y alertas.",
        "- `pros`: 2-4 puntos fuertes breves en español; `cons`: 1-4 puntos débiles en español; `summary`: veredicto de 1-2 frases.",
        "",
        "Anuncios a evaluar:",
    ]

    for listing, benchmark, transit in items:
        price_vs_zone_pct = compute_price_vs_zone_pct(listing, benchmark)
        sqm_part = f", {listing.size_sqm:.0f} m²" if listing.size_sqm is not None else ""
        pct_part = (
            f", {price_vs_zone_pct:+.1f}% vs media zona"
            if price_vs_zone_pct is not None
            else ""
        )
        transit_part = (
            f"Conectividad {transit.transit_score}/100 ({transit.summary})"
            if transit is not None
            else "Transporte N/D"
        )
        desc = re.sub(r"\s+", " ", (listing.description or "").strip())
        if len(desc) > 700:
            desc = desc[:697] + "..."
        if not desc:
            desc = "(Sin descripción)"

        lines.extend(
            [
                f"--- listing_id={listing.id} ---",
                f"Título: {listing.title}",
                f"Tipo: {listing.property_type} | Zona: {listing.zone} ({listing.municipality}) | Precio: {listing.price:.0f} €/mes{sqm_part}{pct_part}",
                f"Transporte: {transit_part}",
                f"Descripción: {desc}",
            ]
        )

    return "\n".join(lines)


def evaluate_listings_gemini_batch(
    items: list[tuple[Listing, dict[str, Any] | None, TransitInfo | None]],
    settings: Settings,
) -> dict[int, OpportunityEvaluation]:
    """Evaluate a batch of listings in one Google Gemini structured JSON call."""
    if not items:
        return {}

    from google import genai
    from google.genai import types

    pct_by_id = {
        listing.id: compute_price_vs_zone_pct(listing, benchmark)
        for listing, benchmark, _ in items
    }
    prompt = _build_gemini_batch_prompt(items)

    client = genai.Client(api_key=settings.gemini_api_key)
    response = client.models.generate_content(
        model=settings.gemini_model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=BatchOpportunityResponse,
            temperature=0.2,
        ),
    )

    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, BatchOpportunityResponse):
        batch_resp = parsed
    else:
        raw_text = (response.text or "").strip()
        if not raw_text:
            raise ValueError("Gemini returned an empty batch response")
        batch_resp = BatchOpportunityResponse.model_validate_json(raw_text)

    results: dict[int, OpportunityEvaluation] = {}
    for item in batch_resp.items:
        if item.listing_id not in pct_by_id:
            continue
        pct = (
            item.price_vs_zone_pct
            if item.price_vs_zone_pct is not None
            else pct_by_id[item.listing_id]
        )
        results[item.listing_id] = OpportunityEvaluation(
            opportunity_score=item.opportunity_score,
            is_seasonal=item.is_seasonal,
            utilities_included=item.utilities_included,
            agency_fee_mentioned=item.agency_fee_mentioned,
            price_vs_zone_pct=pct,
            pros=item.pros,
            cons=item.cons,
            summary=item.summary,
            model_used=settings.gemini_model,
        )
    return results


def _fits_coarse_profile(listing: Listing, profile: SearchProfile) -> bool:
    """Coarse envelope check used to avoid wasting AI quota on out-of-scope listings."""
    if not profile.enabled:
        return False

    if profile.zones:
        allowed_zones = {z.strip().lower() for z in profile.zones if z.strip()}
        listing_zone = (listing.zone or "").strip().lower()
        listing_muni = (listing.municipality or "").strip().lower()
        if listing_zone not in allowed_zones and listing_muni not in allowed_zones:
            return False

    if profile.property_types and listing.property_type not in profile.property_types:
        return False

    if profile.max_price is not None and listing.price > profile.max_price * 1.1:
        return False

    return True


def should_send_to_gemini(
    listing: Listing,
    heuristic_eval: OpportunityEvaluation,
    profiles: list[SearchProfile] | None,
    settings: Settings,
) -> bool:
    """Two-phase gate deciding whether a listing warrants a Gemini API evaluation."""
    if not settings.gemini_api_key:
        return False

    combined_text = f"{listing.title or ''} {listing.description or ''}".strip()
    if len(combined_text) < 25:
        return False

    if heuristic_eval.opportunity_score >= settings.gemini_prefilter_min_score:
        return True

    if profiles and heuristic_eval.opportunity_score >= 40:
        if any(_fits_coarse_profile(listing, p) for p in profiles):
            return True

    return False


def refresh_price_vs_zone_without_ai(
    session: Session,
    existing_eval: AIEvaluation,
    listing: Listing,
    benchmark: dict[str, Any] | None,
) -> AIEvaluation:
    """Recompute price_vs_zone_pct locally for minor price changes (0 Gemini calls)."""
    existing_eval.price_vs_zone_pct = compute_price_vs_zone_pct(listing, benchmark)
    existing_eval.evaluated_at = utcnow()
    session.flush()
    return existing_eval


def _save_evaluation(
    session: Session,
    listing_id: int,
    result: OpportunityEvaluation,
) -> AIEvaluation:
    """Persist or update an AIEvaluation row for a listing."""
    now = utcnow()

    existing = session.execute(
        select(AIEvaluation).where(AIEvaluation.listing_id == listing_id)
    ).scalar_one_or_none()

    pros_json = json.dumps(result.pros, ensure_ascii=False)
    cons_json = json.dumps(result.cons, ensure_ascii=False)

    if existing is not None:
        existing.opportunity_score = result.opportunity_score
        existing.is_seasonal = result.is_seasonal
        existing.utilities_included = result.utilities_included
        existing.agency_fee_mentioned = result.agency_fee_mentioned
        existing.price_vs_zone_pct = result.price_vs_zone_pct
        existing.pros = pros_json
        existing.cons = cons_json
        existing.summary = result.summary
        existing.model_used = result.model_used
        existing.evaluated_at = now
        record = existing
    else:
        record = AIEvaluation(
            listing_id=listing_id,
            opportunity_score=result.opportunity_score,
            is_seasonal=result.is_seasonal,
            utilities_included=result.utilities_included,
            agency_fee_mentioned=result.agency_fee_mentioned,
            price_vs_zone_pct=result.price_vs_zone_pct,
            pros=pros_json,
            cons=cons_json,
            summary=result.summary,
            model_used=result.model_used,
            evaluated_at=now,
        )
        session.add(record)

    session.flush()
    return record


def evaluate_and_save(
    session: Session,
    listing: Listing,
    benchmark: dict[str, Any] | None,
    transit: TransitInfo | None,
    settings: Settings,
) -> AIEvaluation:
    """Evaluate a listing and upsert its AIEvaluation record in the database."""
    result = evaluate_listing(listing, benchmark, transit, settings)
    return _save_evaluation(session, listing.id, result)


def evaluate_batch_and_save(
    session: Session,
    pending: list[tuple[Listing, dict[str, Any] | None, TransitInfo | None]],
    settings: Settings,
    profiles: list[SearchProfile] | None = None,
) -> tuple[dict[int, AIEvaluation], dict[str, int]]:
    """Run 2-phase evaluation: heuristic pre-filter -> batched Gemini with request cap.

    Returns ``(eval_by_listing, stats)`` where ``stats`` tracks
    ``gemini_requests``, ``gemini_evaluated``, and ``heuristic_evaluated``.
    """
    if not pending:
        return {}, {
            "gemini_requests": 0,
            "gemini_evaluated": 0,
            "heuristic_evaluated": 0,
        }

    # Phase 1: free deterministic heuristic for every pending listing.
    heuristic_by_id: dict[int, OpportunityEvaluation] = {}
    candidates: list[tuple[Listing, dict[str, Any] | None, TransitInfo | None]] = []
    for listing, benchmark, transit in pending:
        heuristic_eval = evaluate_listing_heuristic(listing, benchmark, transit)
        heuristic_by_id[listing.id] = heuristic_eval
        if should_send_to_gemini(listing, heuristic_eval, profiles, settings):
            candidates.append((listing, benchmark, transit))

    # Prioritize highest heuristic scores in case max_requests_per_run truncates the tail.
    candidates.sort(
        key=lambda item: heuristic_by_id[item[0].id].opportunity_score,
        reverse=True,
    )

    batch_size = max(1, int(settings.gemini_batch_size))
    max_requests = max(0, int(settings.gemini_max_requests_per_run))

    gemini_by_id: dict[int, OpportunityEvaluation] = {}
    gemini_requests = 0

    for idx in range(0, len(candidates), batch_size):
        if gemini_requests >= max_requests:
            logger.info(
                "Reached GEMINI_MAX_REQUESTS_PER_RUN=%d; keeping heuristic evaluations for remaining %d candidates.",
                max_requests,
                len(candidates) - idx,
            )
            break

        chunk = candidates[idx : idx + batch_size]
        gemini_requests += 1
        try:
            batch_results = evaluate_listings_gemini_batch(chunk, settings)
            gemini_by_id.update(batch_results)
        except Exception as exc:
            logger.warning(
                "Gemini batch evaluation failed for %d listings; keeping heuristic fallback: %s",
                len(chunk),
                exc,
            )

    eval_by_listing: dict[int, AIEvaluation] = {}
    gemini_evaluated = 0
    heuristic_evaluated = 0

    for listing, _, _ in pending:
        if listing.id in gemini_by_id:
            final_eval = gemini_by_id[listing.id]
            gemini_evaluated += 1
        else:
            final_eval = heuristic_by_id[listing.id]
            heuristic_evaluated += 1
        eval_by_listing[listing.id] = _save_evaluation(session, listing.id, final_eval)

    return eval_by_listing, {
        "gemini_requests": gemini_requests,
        "gemini_evaluated": gemini_evaluated,
        "heuristic_evaluated": heuristic_evaluated,
    }

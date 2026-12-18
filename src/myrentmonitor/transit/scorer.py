"""Transit accessibility scoring, text fallback, and cached DB assessment."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.config import Settings
from myrentmonitor.models import (
    Listing,
    TransitAssessment,
    TransitCache,
    TransitInfo,
    utcnow,
)
from myrentmonitor.transit.geocoder import geocode_address
from myrentmonitor.transit.overpass import (
    TransitNetworkIndex,
    fetch_madrid_transit_network,
    query_nearby_transit,
)

logger = logging.getLogger(__name__)

CACHE_TTL_DAYS = 30
MADRID_NETWORK_CACHE_KEY = "madrid_transit_network_v1"
WALKING_METERS_PER_MIN = 80.0

# Regexes for Spanish listing text fallback
_METRO_MENTION_RE = re.compile(
    r"\b(?:estaci[oó]n\s+de\s+)?metro\b",
    re.IGNORECASE,
)
_METRO_STATION_RE = re.compile(
    r"\bmetro\s+(?:de\s+)?([A-ZÁÉÍÓÚÑ][a-zA-ZáéíóúñÁÉÍÓÚÑ\-]+(?:\s+[A-ZÁÉÍÓÚÑ][a-zA-ZáéíóúñÁÉÍÓÚÑ\-]+){0,2})",
)
_METRO_LINE_RE = re.compile(
    r"\b(?:l[ií]neas?\s+([0-9]{1,2}(?:\s*(?:,|y)\s*[0-9]{1,2})*)|\bL([0-9]{1,2})\b)",
    re.IGNORECASE,
)
_CERCANIAS_MENTION_RE = re.compile(
    r"\b(?:cercan[ií]as|renfe)\b",
    re.IGNORECASE,
)
_CERCANIAS_STATION_RE = re.compile(
    r"\b(?:cercan[ií]as|renfe)\s+(?:de\s+)?([A-ZÁÉÍÓÚÑ][a-zA-ZáéíóúñÁÉÍÓÚÑ\-]+(?:\s+[A-ZÁÉÍÓÚÑ][a-zA-ZáéíóúñÁÉÍÓÚÑ\-]+){0,2})",
)
_BUS_MENTION_RE = re.compile(
    r"\b(?:autob[uú]s(?:es)?|bus(?:es)?|emt|parada\s+de\s+autob[uú]s|intercambiador)\b",
    re.IGNORECASE,
)
_MINUTES_NEAR_METRO_RE = re.compile(
    r"(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')\s*(?:andando\s+|a\s+pie\s+)?(?:del?\s+|hasta\s+el\s+)?metro\b"
    r"|\bmetro\b[^.,;\n]{0,40}?(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')",
    re.IGNORECASE,
)
_MINUTES_NEAR_CERCANIAS_RE = re.compile(
    r"(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')\s*(?:andando\s+|a\s+pie\s+)?(?:del?\s+|de\s+|hasta\s+)?(?:cercan[ií]as|renfe)\b"
    r"|\b(?:cercan[ií]as|renfe)\b[^.,;\n]{0,40}?(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')",
    re.IGNORECASE,
)
_MINUTES_NEAR_BUS_RE = re.compile(
    r"(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')\s*(?:andando\s+|a\s+pie\s+)?(?:del?\s+|de\s+la\s+parada\s+de\s+)?(?:autob[uú]s|bus|emt)\b"
    r"|\b(?:autob[uú]s|bus|emt)\b[^.,;\n]{0,40}?(?:a\s+)?(\d{1,2})\s*(?:minutos?|min\.?|')",
    re.IGNORECASE,
)
_VERY_CLOSE_RE = re.compile(
    r"\b(?:junto\s+al|al\s+lado\s+del|en\s+la\s+puerta|frente\s+al|pegado\s+al)\b",
    re.IGNORECASE,
)
_NON_STATION_WORDS = {
    "de",
    "del",
    "la",
    "el",
    "en",
    "con",
    "por",
    "para",
    "muy",
    "cerca",
    "linea",
    "línea",
    "lineas",
    "líneas",
    "madrid",
    "minutos",
    "min",
    "andando",
    "y",
    "o",
}


def compute_transit_score(
    nearest_metro_m: float | None,
    nearest_cercanias_m: float | None,
    bus_stops_300m: int,
    nearest_bus_m: float | None,
) -> int:
    """Compute a 0–100 public transit accessibility score.

    Breakdown:
    - Metro proximity: up to 50 pts (<=250m: 50, <=500m: 40, <=800m: 25, <=1200m: 10)
    - Cercanías proximity: up to 25 pts (<=400m: 25, <=800m: 18, <=1200m: 10)
    - Bus connectivity: up to 25 pts (stops within 300m + nearest bus distance)
    """
    metro_pts = 0
    if nearest_metro_m is not None:
        if nearest_metro_m <= 250:
            metro_pts = 50
        elif nearest_metro_m <= 500:
            metro_pts = 40
        elif nearest_metro_m <= 800:
            metro_pts = 25
        elif nearest_metro_m <= 1200:
            metro_pts = 10

    cercanias_pts = 0
    if nearest_cercanias_m is not None:
        if nearest_cercanias_m <= 400:
            cercanias_pts = 25
        elif nearest_cercanias_m <= 800:
            cercanias_pts = 18
        elif nearest_cercanias_m <= 1200:
            cercanias_pts = 10

    bus_count_pts = 0
    if bus_stops_300m >= 4:
        bus_count_pts = 15
    elif bus_stops_300m >= 2:
        bus_count_pts = 11
    elif bus_stops_300m >= 1:
        bus_count_pts = 7

    bus_dist_pts = 0
    if nearest_bus_m is not None:
        if nearest_bus_m <= 150:
            bus_dist_pts = 10
        elif nearest_bus_m <= 300:
            bus_dist_pts = 7
        elif nearest_bus_m <= 500:
            bus_dist_pts = 4
    elif bus_stops_300m > 0:
        bus_dist_pts = 7

    bus_pts = min(25, bus_count_pts + bus_dist_pts)
    total = metro_pts + cercanias_pts + bus_pts
    return max(0, min(100, int(total)))


def _format_summary(
    nearest_metro_name: str | None,
    nearest_metro_distance_m: float | None,
    nearest_metro_lines: str | None,
    nearest_cercanias_name: str | None,
    nearest_cercanias_distance_m: float | None,
    bus_stops_within_300m: int,
    nearest_bus_distance_m: float | None,
) -> str:
    """Format a concise human-readable transit summary."""
    parts: list[str] = []
    if nearest_metro_distance_m is not None:
        metro_label = nearest_metro_name or "station"
        line_suffix = f" ({nearest_metro_lines})" if nearest_metro_lines else ""
        parts.append(f"Metro {metro_label}{line_suffix} at {round(nearest_metro_distance_m)}m")
    if nearest_cercanias_distance_m is not None:
        cerc_label = nearest_cercanias_name or "station"
        parts.append(f"Cercanías {cerc_label} at {round(nearest_cercanias_distance_m)}m")
    if bus_stops_within_300m > 0:
        dist_note = (
            f" (nearest {round(nearest_bus_distance_m)}m)"
            if nearest_bus_distance_m is not None
            else ""
        )
        parts.append(f"{bus_stops_within_300m} bus stops within 300m{dist_note}")
    elif nearest_bus_distance_m is not None:
        parts.append(f"Nearest bus at {round(nearest_bus_distance_m)}m")

    return "; ".join(parts) if parts else "No nearby transit data found"


def _extract_minutes(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    if not match:
        return None
    for group in match.groups():
        if group:
            try:
                minutes = int(group)
                if 1 <= minutes <= 30:
                    return minutes
            except ValueError:
                continue
    return None


def _clean_station_candidate(candidate: str | None) -> str | None:
    if not candidate:
        return None
    tokens = candidate.strip().split()
    kept: list[str] = []
    for token in tokens:
        if token.lower() in _NON_STATION_WORDS:
            break
        kept.append(token)
    return " ".join(kept) if kept else None


def extract_transit_from_text(text: str) -> TransitAssessment:
    """Heuristic/regex fallback extracting transit cues from Spanish listing text."""
    content = text or ""

    nearest_metro_name: str | None = None
    nearest_metro_distance_m: float | None = None
    nearest_metro_lines: str | None = None
    nearest_cercanias_name: str | None = None
    nearest_cercanias_distance_m: float | None = None
    bus_stops_within_300m = 0
    nearest_bus_distance_m: float | None = None

    if _METRO_MENTION_RE.search(content):
        metro_station_match = _METRO_STATION_RE.search(content)
        if metro_station_match:
            nearest_metro_name = _clean_station_candidate(metro_station_match.group(1))

        mins = _extract_minutes(_MINUTES_NEAR_METRO_RE, content)
        if mins is not None:
            nearest_metro_distance_m = float(mins * WALKING_METERS_PER_MIN)
        elif _VERY_CLOSE_RE.search(content):
            nearest_metro_distance_m = 200.0
        else:
            nearest_metro_distance_m = 450.0

        line_nums: list[str] = []
        for match in _METRO_LINE_RE.finditer(content):
            raw_group = match.group(1) or match.group(2) or ""
            for num in re.findall(r"\d{1,2}", raw_group):
                label = f"L{num}"
                if label not in line_nums:
                    line_nums.append(label)
        if line_nums:
            nearest_metro_lines = ", ".join(line_nums)

    if _CERCANIAS_MENTION_RE.search(content):
        cerc_match = _CERCANIAS_STATION_RE.search(content)
        if cerc_match:
            nearest_cercanias_name = _clean_station_candidate(cerc_match.group(1))

        mins = _extract_minutes(_MINUTES_NEAR_CERCANIAS_RE, content)
        if mins is not None:
            nearest_cercanias_distance_m = float(mins * WALKING_METERS_PER_MIN)
        elif _VERY_CLOSE_RE.search(content):
            nearest_cercanias_distance_m = 300.0
        else:
            nearest_cercanias_distance_m = 600.0

    if _BUS_MENTION_RE.search(content):
        mins = _extract_minutes(_MINUTES_NEAR_BUS_RE, content)
        if mins is not None:
            nearest_bus_distance_m = float(mins * WALKING_METERS_PER_MIN)
        elif _VERY_CLOSE_RE.search(content):
            nearest_bus_distance_m = 100.0
        else:
            nearest_bus_distance_m = 200.0

        bus_stops_within_300m = 2 if nearest_bus_distance_m <= 300.0 else 0

    score = compute_transit_score(
        nearest_metro_m=nearest_metro_distance_m,
        nearest_cercanias_m=nearest_cercanias_distance_m,
        bus_stops_300m=bus_stops_within_300m,
        nearest_bus_m=nearest_bus_distance_m,
    )
    summary = _format_summary(
        nearest_metro_name=nearest_metro_name,
        nearest_metro_distance_m=nearest_metro_distance_m,
        nearest_metro_lines=nearest_metro_lines,
        nearest_cercanias_name=nearest_cercanias_name,
        nearest_cercanias_distance_m=nearest_cercanias_distance_m,
        bus_stops_within_300m=bus_stops_within_300m,
        nearest_bus_distance_m=nearest_bus_distance_m,
    )
    return TransitAssessment(
        transit_score=score,
        nearest_metro_name=nearest_metro_name,
        nearest_metro_distance_m=nearest_metro_distance_m,
        nearest_metro_lines=nearest_metro_lines,
        nearest_cercanias_name=nearest_cercanias_name,
        nearest_cercanias_distance_m=nearest_cercanias_distance_m,
        bus_stops_within_300m=bus_stops_within_300m,
        nearest_bus_distance_m=nearest_bus_distance_m,
        summary=summary,
        source="text_fallback",
    )


def _assessment_from_overpass_payload(
    payload: dict[str, Any],
    source: str,
) -> TransitAssessment:
    """Convert an Overpass/cache dict payload into a TransitAssessment DTO."""
    metro = payload.get("nearest_metro") if isinstance(payload.get("nearest_metro"), dict) else {}
    cerc = (
        payload.get("nearest_cercanias")
        if isinstance(payload.get("nearest_cercanias"), dict)
        else {}
    )

    nearest_metro_name = payload.get("nearest_metro_name", metro.get("name"))
    nearest_metro_distance_m = payload.get(
        "nearest_metro_distance_m", metro.get("distance_m")
    )
    nearest_metro_lines = payload.get("nearest_metro_lines", metro.get("lines"))
    nearest_cercanias_name = payload.get("nearest_cercanias_name", cerc.get("name"))
    nearest_cercanias_distance_m = payload.get(
        "nearest_cercanias_distance_m", cerc.get("distance_m")
    )
    bus_stops_within_300m = int(payload.get("bus_stops_within_300m") or 0)
    nearest_bus_distance_m = payload.get("nearest_bus_distance_m")

    score = compute_transit_score(
        nearest_metro_m=nearest_metro_distance_m,
        nearest_cercanias_m=nearest_cercanias_distance_m,
        bus_stops_300m=bus_stops_within_300m,
        nearest_bus_m=nearest_bus_distance_m,
    )
    summary = _format_summary(
        nearest_metro_name=nearest_metro_name,
        nearest_metro_distance_m=nearest_metro_distance_m,
        nearest_metro_lines=nearest_metro_lines,
        nearest_cercanias_name=nearest_cercanias_name,
        nearest_cercanias_distance_m=nearest_cercanias_distance_m,
        bus_stops_within_300m=bus_stops_within_300m,
        nearest_bus_distance_m=nearest_bus_distance_m,
    )
    return TransitAssessment(
        transit_score=score,
        nearest_metro_name=nearest_metro_name,
        nearest_metro_distance_m=nearest_metro_distance_m,
        nearest_metro_lines=nearest_metro_lines,
        nearest_cercanias_name=nearest_cercanias_name,
        nearest_cercanias_distance_m=nearest_cercanias_distance_m,
        bus_stops_within_300m=bus_stops_within_300m,
        nearest_bus_distance_m=nearest_bus_distance_m,
        summary=summary,
        source=source,  # type: ignore[arg-type]
    )


def _is_cache_fresh(updated_at: datetime, now: datetime) -> bool:
    """Return True if a TransitCache timestamp is within CACHE_TTL_DAYS."""
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return (now - updated_at) <= timedelta(days=CACHE_TTL_DAYS)


def load_or_fetch_madrid_transit_index(
    session: Session,
    settings: Settings,
    use_network: bool = True,
) -> TransitNetworkIndex | None:
    """Load the regional Madrid transit index from cache or download it once (O(1))."""
    now = utcnow()
    cached = session.get(TransitCache, MADRID_NETWORK_CACHE_KEY)
    if cached is not None and _is_cache_fresh(cached.updated_at, now):
        try:
            payload = json.loads(cached.payload_json)
            if isinstance(payload, dict) and (
                payload.get("metro") or payload.get("cercanias") or payload.get("bus")
            ):
                return TransitNetworkIndex(payload, freshly_fetched=False)
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("Invalid regional TransitCache JSON: %s", exc)

    if not use_network:
        return None

    network = fetch_madrid_transit_network(
        overpass_url=settings.overpass_url,
        user_agent=settings.user_agent,
    )
    if network is None:
        return None

    payload_json = json.dumps(network, ensure_ascii=False, separators=(",", ":"))
    if cached is None:
        session.add(
            TransitCache(
                cell_key=MADRID_NETWORK_CACHE_KEY,
                payload_json=payload_json,
                updated_at=now,
            )
        )
    else:
        cached.payload_json = payload_json
        cached.updated_at = now
    session.flush()
    return TransitNetworkIndex(network, freshly_fetched=True)


def assess_listing_transit(
    session: Session,
    listing: Listing,
    settings: Settings,
    use_network: bool = True,
    network_index: TransitNetworkIndex | None = None,
) -> TransitInfo:
    """Assess public transit accessibility for a listing and persist TransitInfo.

    When ``network_index`` is provided (O(1) regional snapshot), distances are computed
    directly in memory with zero per-listing HTTP requests. Otherwise falls back to
    the 30-day per-cell ``TransitCache`` + Overpass or Spanish text extraction.
    """
    lat = listing.latitude
    lon = listing.longitude

    if lat is None or lon is None:
        coords = geocode_address(
            address=listing.address,
            zone=listing.zone,
            municipality=listing.municipality,
            user_agent=settings.user_agent,
            use_network=use_network,
        )
        if coords is not None:
            lat, lon = coords
            listing.latitude = lat
            listing.longitude = lon

    assessment: TransitAssessment | None = None
    now = utcnow()

    if lat is not None and lon is not None:
        if network_index is not None:
            local_data = network_index.query_nearby(lat=lat, lon=lon)
            assessment = _assessment_from_overpass_payload(
                local_data,
                source="overpass" if network_index.freshly_fetched else "cache",
            )
        else:
            cell_key = f"{lat:.3f},{lon:.3f}"
            cached = session.get(TransitCache, cell_key)
            if cached is not None and _is_cache_fresh(cached.updated_at, now):
                try:
                    payload = json.loads(cached.payload_json)
                    if isinstance(payload, dict):
                        assessment = _assessment_from_overpass_payload(
                            payload, source="cache"
                        )
                except (json.JSONDecodeError, ValueError) as exc:
                    logger.warning("Invalid TransitCache JSON for %s: %s", cell_key, exc)

            if assessment is None and use_network:
                overpass_data = query_nearby_transit(
                    lat=lat,
                    lon=lon,
                    overpass_url=settings.overpass_url,
                    user_agent=settings.user_agent,
                )
                if overpass_data is not None:
                    payload_json = json.dumps(overpass_data, ensure_ascii=False)
                    if cached is None:
                        cached = TransitCache(
                            cell_key=cell_key,
                            payload_json=payload_json,
                            updated_at=now,
                        )
                        session.add(cached)
                    else:
                        cached.payload_json = payload_json
                        cached.updated_at = now
                    assessment = _assessment_from_overpass_payload(
                        overpass_data, source="overpass"
                    )

    if assessment is None:
        combined_text = f"{listing.title or ''}\n{listing.description or ''}"
        assessment = extract_transit_from_text(combined_text)

    existing = session.execute(
        select(TransitInfo).where(TransitInfo.listing_id == listing.id)
    ).scalar_one_or_none()

    if existing is None:
        transit_info = TransitInfo(
            listing_id=listing.id,
            transit_score=assessment.transit_score,
            nearest_metro_name=assessment.nearest_metro_name,
            nearest_metro_distance_m=assessment.nearest_metro_distance_m,
            nearest_metro_lines=assessment.nearest_metro_lines,
            nearest_cercanias_name=assessment.nearest_cercanias_name,
            nearest_cercanias_distance_m=assessment.nearest_cercanias_distance_m,
            bus_stops_within_300m=assessment.bus_stops_within_300m,
            nearest_bus_distance_m=assessment.nearest_bus_distance_m,
            summary=assessment.summary,
            source=assessment.source,
            updated_at=now,
        )
        session.add(transit_info)
    else:
        existing.transit_score = assessment.transit_score
        existing.nearest_metro_name = assessment.nearest_metro_name
        existing.nearest_metro_distance_m = assessment.nearest_metro_distance_m
        existing.nearest_metro_lines = assessment.nearest_metro_lines
        existing.nearest_cercanias_name = assessment.nearest_cercanias_name
        existing.nearest_cercanias_distance_m = assessment.nearest_cercanias_distance_m
        existing.bus_stops_within_300m = assessment.bus_stops_within_300m
        existing.nearest_bus_distance_m = assessment.nearest_bus_distance_m
        existing.summary = assessment.summary
        existing.source = assessment.source
        existing.updated_at = now
        transit_info = existing

    session.flush()
    return transit_info

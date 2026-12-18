"""Direct REST JSON connector for Homiii coliving and room rentals in Madrid."""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

import httpx
from bs4 import BeautifulSoup

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

HOMIII_BASE_URL = "https://homiii.com"
HOMIII_API_URL = "https://homiii.com/wp-json/homiii/v1/habitaciones_ver"

_STREET_RE = re.compile(
    r"\b(?:calle|c/|avenida|avda\.?|paseo|plaza|ronda|glorieta)\b",
    re.IGNORECASE,
)
_ELEVATOR_NEGATIVE = re.compile(r"\bsin\s+ascensor\b", re.IGNORECASE)
_ELEVATOR_POSITIVE = re.compile(r"\b(?:con\s+)?ascensor\b", re.IGNORECASE)
_UNFURNISHED_RE = re.compile(
    r"\bsin\s+amueblar\b|\bno\s+amueblad[oa]\b|\bunfurnished\b",
    re.IGNORECASE,
)
_STUDIO_TITLE_RE = re.compile(r"\b(?:estudio|studio)\b", re.IGNORECASE)


def _clean_html_text(raw_html: Any) -> str:
    if not raw_html:
        return ""
    text = BeautifulSoup(str(raw_html), "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _parse_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("€", "").replace(" ", "")
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_homiii_availability(value: Any) -> date | None:
    """Parse Homiii `proxima_disponibilidad` strings (`YYYY-MM-DD`, `DD/MM/YYYY`, or immediate)."""
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None

    iso_match = re.search(r"(\d{4})-(\d{2})-(\d{2})", cleaned)
    if iso_match:
        try:
            return date(
                int(iso_match.group(1)),
                int(iso_match.group(2)),
                int(iso_match.group(3)),
            )
        except ValueError:
            return None

    dmy_match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", cleaned)
    if dmy_match:
        try:
            return date(
                int(dmy_match.group(3)),
                int(dmy_match.group(2)),
                int(dmy_match.group(1)),
            )
        except ValueError:
            return None

    lowered = cleaned.lower()
    if any(tok in lowered for tok in ("inmediata", "disponible", "ahora", "hoy")):
        return date.today()
    return None


def _extract_address_from_building(edificio: str) -> str | None:
    if not edificio or not _STREET_RE.search(edificio):
        return None
    # Often looks like "Edificio en calle Lagasca. Habitaciones premium."
    cleaned = re.sub(
        r"^(?:edificio|piso|residencia|coliving)\s+(?:en\s+)?",
        "",
        edificio.strip(),
        flags=re.IGNORECASE,
    )
    first_clause = cleaned.split(".")[0].strip()
    return first_clause or edificio.strip()


def parse_homiii_json(payload: Any) -> list[RawListing]:
    """Parse Homiii `/wp-json/homiii/v1/habitaciones_ver` JSON list into RawListings."""
    if not isinstance(payload, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for item in payload:
        if not isinstance(item, dict):
            continue

        external_id = str(item.get("id") or "").strip()
        if not external_id or external_id in seen_ids:
            continue

        price = _parse_float(item.get("precio"))
        if price is None or price <= 0:
            continue

        numero = str(item.get("numero") or "").strip()
        edificio = re.sub(r"\s+", " ", str(item.get("edificio") or "")).strip()
        municipio = str(item.get("municipio") or "").strip()
        distrito = str(item.get("distrito") or "").strip()
        avail = str(item.get("proxima_disponibilidad") or "").strip()

        clean_desc = _clean_html_text(item.get("descripcion"))
        suministros = _parse_float(item.get("suministros"))

        desc_parts: list[str] = []
        if clean_desc:
            desc_parts.append(clean_desc)
        if suministros is not None:
            if suministros == 0.0:
                desc_parts.append("Gastos incluidos (suministros: 0 €/mes).")
            elif suministros > 0.0:
                desc_parts.append(f"Suministros aparte: {suministros:.0f} €/mes.")
        if avail:
            desc_parts.append(f"Próxima disponibilidad: {avail}.")

        full_description = " ".join(desc_parts).strip()

        if edificio and numero:
            title = f"Habitación {numero} · {edificio}"
        elif edificio:
            title = edificio
        elif numero:
            title = f"Habitación {numero} en Homiii"
        else:
            title = f"Habitación Homiii #{external_id}"

        if distrito:
            zone, inferred_muni = infer_zone_and_municipality(
                f"{distrito} {municipio}", fallback_zone=distrito
            )
        elif municipio and municipio.lower() != "madrid":
            zone, inferred_muni = infer_zone_and_municipality(
                municipio, fallback_zone=municipio
            )
        else:
            zone_hint = " ".join(part for part in (edificio, clean_desc) if part)
            zone, inferred_muni = infer_zone_and_municipality(
                zone_hint, fallback_zone=municipio or "Madrid"
            )

        if municipio:
            _, normalized_muni = infer_zone_and_municipality(
                municipio, fallback_zone=municipio
            )
            final_municipality = normalized_muni or inferred_muni
        else:
            final_municipality = inferred_muni

        media_raw = item.get("media")
        raw_media_urls: list[str] = []
        if isinstance(media_raw, list):
            for entry in media_raw:
                if not isinstance(entry, dict):
                    continue
                fmt = str(entry.get("format") or "image").strip().lower()
                media_url = entry.get("media_url")
                if fmt == "image" and isinstance(media_url, str) and media_url.strip():
                    raw_media_urls.append(media_url.strip())
        image_urls = normalize_image_urls(
            raw_media_urls, base_url=HOMIII_BASE_URL, limit=8
        )

        size_sqm = extract_sqm(clean_desc)
        prop_type: PropertyTypeLiteral = (
            "studio" if _STUDIO_TITLE_RE.search(title) else "room"
        )
        attrs = extract_rental_attributes(title, full_description, prop_type)
        is_shared = True if prop_type == "room" else attrs["is_shared"]
        is_furnished = not bool(_UNFURNISHED_RE.search(full_description))

        has_elevator: bool | None = None
        if _ELEVATOR_NEGATIVE.search(full_description):
            has_elevator = False
        elif _ELEVATOR_POSITIVE.search(full_description):
            has_elevator = True

        address = _extract_address_from_building(edificio)
        available_from = _parse_homiii_availability(avail)
        url = f"{HOMIII_BASE_URL}/alojamiento/{external_id}"

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="homiii",
                url=url,
                title=title,
                description=full_description,
                property_type=prop_type,
                zone=zone,
                municipality=final_municipality,
                address=address,
                price=price,
                size_sqm=size_sqm,
                has_elevator=has_elevator,
                is_furnished=is_furnished,
                image_urls=image_urls,
                is_shared=is_shared,
                max_roommates=attrs["max_roommates"],
                has_private_bathroom=attrs["has_private_bathroom"],
                has_terrace=attrs["has_terrace"],
                available_from=available_from,
            )
        )

    return listings


class HomiiiConnector(BaseConnector):
    """Fetches Madrid & surroundings rooms from Homiii's public WordPress REST API."""

    name = "homiii"

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "application/json",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        }
        try:
            with httpx.Client(
                timeout=20.0, follow_redirects=True, headers=headers
            ) as client:
                resp = client.get(HOMIII_API_URL)
        except httpx.HTTPError as exc:
            logger.warning("Homiii API request failed: %s", type(exc).__name__)
            return []

        if resp.status_code != 200:
            logger.warning("Homiii API returned HTTP %d.", resp.status_code)
            return []

        try:
            payload = resp.json()
        except ValueError:
            logger.warning("Homiii API returned invalid JSON.")
            return []

        listings = parse_homiii_json(payload)
        logger.info("HomiiiConnector extracted %d listings.", len(listings))
        return listings

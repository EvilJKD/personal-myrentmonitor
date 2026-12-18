"""WordPress REST + hiring API connector for Be Casa Apartments in Madrid."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from datetime import date
from typing import Any

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

BECASA_BASE_URL = "https://www.becasaapartments.com"
BECASA_SUBVIVIENDA_API_URL = (
    "https://www.becasaapartments.com/wp-json/wp/v2/subvivienda"
)
BECASA_CONTRATACION_URL_TEMPLATE = (
    "https://www.becasaapartments.com/wp-json/becasa/v1/contratacion/subvivienda/{id}"
)

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_PAGES = 10
_DEFAULT_MAX_DETAIL_FETCHES = 150

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_NON_MADRID_SLUG_PREFIXES = (
    "sant-cugat",
    "barakaldo",
    "bilbao",
    "malaga",
    "valencia",
)

_BECASA_BUILDING_LOCATIONS: list[tuple[str, tuple[str, str]]] = [
    (
        "san sebastian de los reyes",
        ("San Sebastian de los Reyes", "San Sebastian de los Reyes"),
    ),
    ("boadilla", ("Boadilla del Monte", "Boadilla del Monte")),
    ("rivas", ("Rivas-Vaciamadrid", "Rivas-Vaciamadrid")),
    ("valdebebas", ("Hortaleza", "Madrid")),
    ("alcobendas", ("Alcobendas", "Alcobendas")),
]

_SHARED_SUITE_RE = re.compile(
    r"\b(?:suite|habitacion)\s+en\s+(?:apartamento|piso)\b"
)
_SHARED_APT_ROOMS_RE = re.compile(
    r"\b(?:apartamento|piso)\s+(?:de\s+)?(\d{1,2})\s*"
    r"(?:dorm(?:itorio(?:s)?|\.)?|hab(?:itacion(?:es)?|\.)?)\b"
)
_TERRACE_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+(?:terraza|balcon|atico)|no\s+tiene\s+(?:terraza|balcon)|no\s+(?:terrace|balcony))\b"
)
_TERRACE_POSITIVE_RE = re.compile(r"\b(?:terrazas?|balcon(?:es)?|aticos?)\b")
_ELEVATOR_NEGATIVE_RE = re.compile(r"\bsin\s+ascensor(?:es)?\b")
_ELEVATOR_POSITIVE_RE = re.compile(r"\bascensor(?:es)?\b")


def _becasa_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": BECASA_BASE_URL,
    }


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        cleaned = re.sub(r"(?:€|eur(?:os)?)", "", value, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", "", cleaned).strip()
        if not cleaned:
            return None
        if "," in cleaned and "." in cleaned:
            if cleaned.rfind(",") > cleaned.rfind("."):
                cleaned = cleaned.replace(".", "").replace(",", ".")
            else:
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            cleaned = cleaned.replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(?:\.\d{3})+", cleaned):
            cleaned = cleaned.replace(".", "")
        try:
            num = float(cleaned)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
    return None


def _clean_html_text(raw: Any) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(str(raw), "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def _parse_iso_date(raw: Any) -> date | None:
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if len(cleaned) < 10:
        return None
    try:
        return date.fromisoformat(cleaned[:10])
    except ValueError:
        return None


def is_becasa_madrid_zone(payload: Any) -> bool:
    """Return True strictly when a Be Casa `contratacion` payload belongs to Madrid."""
    if not isinstance(payload, dict):
        return False
    zona = payload.get("zona")
    if not isinstance(zona, str):
        return False
    return strip_accents(zona).strip() == "madrid"


def _resolve_becasa_zone(edificio: str, address: str) -> tuple[str, str]:
    building_norm = strip_accents(edificio)
    for token, resolved in _BECASA_BUILDING_LOCATIONS:
        if token in building_norm:
            return resolved

    address_norm = strip_accents(address)
    for token, resolved in _BECASA_BUILDING_LOCATIONS:
        if token in address_norm:
            return resolved

    return infer_zone_and_municipality(
        f"{edificio} {address}", fallback_zone="Madrid"
    )


def _collect_becasa_images(payload: dict[str, Any]) -> list[str]:
    candidates: list[str | None] = []

    def _append_val(val: Any) -> None:
        if isinstance(val, str) and val.strip():
            candidates.append(val.strip())
        elif isinstance(val, dict):
            for key in ("url", "src", "source_url"):
                nested = val.get(key)
                if isinstance(nested, str) and nested.strip():
                    candidates.append(nested.strip())
                    break
        elif isinstance(val, list):
            for entry in val:
                _append_val(entry)

    _append_val(payload.get("image"))
    _append_val(payload.get("images"))
    return normalize_image_urls(candidates, base_url=BECASA_BASE_URL, limit=8)


def parse_becasa_contratacion_item(
    payload: Any,
    wp_item: dict[str, Any] | None = None,
    ref_date: date | None = None,
) -> RawListing | None:
    """Parse one Be Casa `contratacion/subvivienda/{id}` JSON payload into `RawListing`."""
    if not isinstance(payload, dict):
        return None

    if not is_becasa_madrid_zone(payload):
        return None

    raw_id = payload.get("id")
    if (
        raw_id is None
        or isinstance(raw_id, (bool, dict, list))
        or not str(raw_id).strip()
    ) and isinstance(wp_item, dict):
        raw_id = wp_item.get("id")
    if (
        raw_id is None
        or isinstance(raw_id, (bool, dict, list))
        or not str(raw_id).strip()
    ):
        return None
    external_id = str(raw_id).strip()

    price = _as_finite_float(payload.get("price_long"))
    if price is None or not math.isfinite(price) or price <= 0:
        return None

    wp_dict = wp_item if isinstance(wp_item, dict) else {}
    wp_title_obj = wp_dict.get("title")
    wp_title = _clean_html_text(
        wp_title_obj.get("rendered") if isinstance(wp_title_obj, dict) else wp_title_obj
    )
    unit_title = _clean_html_text(payload.get("title"))
    edificio = re.sub(r"\s+", " ", str(payload.get("edificio") or "")).strip()

    base_title = unit_title or wp_title or f"Apartamento Be Casa #{external_id}"
    if edificio and strip_accents(edificio) not in strip_accents(base_title):
        title = f"{edificio} · {base_title}"
    else:
        title = base_title

    permalink = str(payload.get("permalink") or "").strip()
    wp_link = str(wp_dict.get("link") or "").strip()
    url = permalink or wp_link or f"{BECASA_BASE_URL}/?p={external_id}"

    bedrooms = _as_int(payload.get("bedrooms"))
    if bedrooms is not None and bedrooms < 0:
        bedrooms = None

    # Do NOT pass slug containing "coliving" to normalize_property_type().
    classification_title = unit_title or wp_title or ""
    classification_norm = strip_accents(classification_title)
    is_shared_suite = bool(_SHARED_SUITE_RE.search(classification_norm))

    if is_shared_suite:
        property_type: PropertyTypeLiteral = "room"
        is_shared = True
        rooms: int | None = 1
    else:
        property_type = normalize_property_type(classification_title, rooms=bedrooms)
        is_shared = property_type == "room"
        rooms = 0 if property_type == "studio" else bedrooms
        if rooms is not None and rooms < 0:
            rooms = None

    bathrooms = _as_int(payload.get("bathrooms"))
    if bathrooms is not None and bathrooms < 0:
        bathrooms = None

    size_sqm = _as_finite_float(payload.get("area_m2"))
    if size_sqm is not None and (not math.isfinite(size_sqm) or size_sqm <= 0):
        size_sqm = None

    raw_address = re.sub(r"\s+", " ", str(payload.get("address") or "")).strip()
    zone, municipality = _resolve_becasa_zone(edificio, raw_address)

    if raw_address and edificio and strip_accents(edificio) not in strip_accents(raw_address):
        address: str | None = f"{raw_address}, {edificio}"
    elif raw_address:
        address = raw_address
    elif edificio:
        address = edificio
    else:
        address = None
    if address:
        address = address[:500]

    raw_floor = payload.get("floor")
    if raw_floor is not None and not isinstance(raw_floor, (bool, dict, list)):
        floor = str(raw_floor).strip() or None
    else:
        floor = None

    stay_label = re.sub(r"\s+", " ", str(payload.get("stay_label") or "")).strip()
    first_char_label = re.sub(
        r"\s+", " ", str(payload.get("first_char_label") or "")
    ).strip()
    price_label_value = _clean_html_text(payload.get("price_label_value"))
    is_demanded = payload.get("is_demanded") is True

    desc_parts: list[str] = []
    if edificio and raw_address:
        desc_parts.append(f"{edificio} ({raw_address}).")
    elif edificio:
        desc_parts.append(f"{edificio}.")
    elif raw_address:
        desc_parts.append(f"{raw_address}.")

    if stay_label:
        desc_parts.append(f"{stay_label}.")
    if first_char_label:
        desc_parts.append(f"{first_char_label}.")
    if price_label_value:
        desc_parts.append(f"{price_label_value}.")
    if is_demanded:
        desc_parts.append("Alta demanda (muy demandado).")

    description = " ".join(desc_parts).strip()

    first_char_norm = strip_accents(first_char_label)
    if "sin amueblar" in first_char_norm or "no amueblad" in first_char_norm:
        is_furnished: bool | None = False
    elif "amueblad" in first_char_norm:
        is_furnished = True
    else:
        is_furnished = None

    slug = str(payload.get("slug") or wp_dict.get("slug") or "").strip()
    slug_words = strip_accents(slug).replace("-", " ")
    terrace_hint = f"{strip_accents(unit_title)} {slug_words} {strip_accents(description)}"
    attrs = extract_rental_attributes(unit_title, description, property_type)

    if _TERRACE_NEGATIVE_RE.search(terrace_hint):
        has_terrace: bool | None = False
    elif _TERRACE_POSITIVE_RE.search(terrace_hint):
        has_terrace = True
    else:
        has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

    elev_hint = strip_accents(f"{unit_title} {description}")
    if _ELEVATOR_NEGATIVE_RE.search(elev_hint):
        has_elevator: bool | None = False
    elif _ELEVATOR_POSITIVE_RE.search(elev_hint):
        has_elevator = True
    else:
        has_elevator = None

    max_roommates: int | None = None
    if is_shared:
        apt_rooms_match = _SHARED_APT_ROOMS_RE.search(
            f"{classification_norm} {slug_words}"
        )
        if apt_rooms_match:
            parsed_rm = int(apt_rooms_match.group(1))
            if 1 <= parsed_rm <= 15:
                max_roommates = parsed_rm
        if max_roommates is None and attrs["max_roommates"] is not None:
            max_roommates = int(attrs["max_roommates"])
        if max_roommates is None and bedrooms is not None and bedrooms >= 2:
            max_roommates = bedrooms

    has_private_bathroom: bool | None = True
    if is_shared and attrs["has_private_bathroom"] is False:
        has_private_bathroom = False

    effective_ref_date = ref_date or date.today()
    if is_demanded:
        available_from: date | None = effective_ref_date
    else:
        available_from = (
            _parse_iso_date(payload.get("available_from")) or effective_ref_date
        )

    image_urls = _collect_becasa_images(payload)
    fingerprint = hashlib.sha256(
        f"becasa:{external_id}".encode("utf-8")
    ).hexdigest()[:32]

    try:
        return RawListing(
            external_id=external_id,
            source="becasa",
            url=url,
            title=title[:500],
            description=description[:2000],
            property_type=property_type,
            zone=zone,
            municipality=municipality,
            address=address,
            price=round(price, 2),
            size_sqm=size_sqm,
            rooms=rooms,
            bathrooms=bathrooms,
            floor=floor[:64] if floor else None,
            has_elevator=has_elevator,
            is_furnished=is_furnished,
            image_urls=image_urls,
            is_shared=is_shared,
            max_roommates=max_roommates,
            has_private_bathroom=has_private_bathroom,
            has_terrace=has_terrace,
            available_from=available_from,
            fingerprint=fingerprint,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        logger.debug("Skipping malformed Be Casa item %s: %s", external_id, exc)
        return None


def _matches_profile(listing: RawListing, profile: SearchProfile) -> bool:
    """Return True if `listing` satisfies the filters of `profile`."""
    if profile.property_types and listing.property_type not in profile.property_types:
        return False

    is_shared_listing = listing.is_shared is True or listing.property_type == "room"
    if profile.living_arrangement == "shared" and not is_shared_listing:
        return False
    if profile.living_arrangement == "entire_place" and is_shared_listing:
        return False

    if profile.min_price is not None and listing.price < profile.min_price:
        return False
    if profile.max_price is not None and listing.price > profile.max_price:
        return False

    if (
        profile.min_sqm is not None
        and listing.size_sqm is not None
        and listing.size_sqm < profile.min_sqm
    ):
        return False

    if profile.zones:
        haystack = strip_accents(
            f"{listing.zone} {listing.municipality} {listing.address or ''} {listing.title}"
        )
        if not any(strip_accents(z) in haystack for z in profile.zones if z.strip()):
            return False

    if profile.private_bathroom_only and listing.has_private_bathroom is not True:
        return False
    if profile.terrace_only and listing.has_terrace is not True:
        return False
    if profile.elevator_only and listing.has_elevator is not True:
        return False
    if profile.furnished_only and listing.is_furnished is not True:
        return False
    if (
        profile.max_roommates is not None
        and listing.max_roommates is not None
        and listing.max_roommates > profile.max_roommates
    ):
        return False

    return True


def _is_candidate_wp_item(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    lang = item.get("lang")
    if lang not in (None, "es"):
        return False
    slug = strip_accents(str(item.get("slug") or "").strip())
    if slug.startswith(_NON_MADRID_SLUG_PREFIXES):
        return False
    return True


def _format_detail_url(template: str, sub_id: str) -> str:
    if "{id}" in template:
        return template.format(id=sub_id)
    if "{sub_id}" in template:
        return template.format(sub_id=sub_id)
    return template.format(sub_id)


class BeCasaConnector(BaseConnector):
    """WordPress catalog + hiring API connector for Be Casa Apartments in Madrid."""

    name = "becasa"

    def __init__(
        self,
        catalog_url: str = BECASA_SUBVIVIENDA_API_URL,
        detail_url_template: str = BECASA_CONTRATACION_URL_TEMPLATE,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.catalog_url = catalog_url
        self.detail_url_template = detail_url_template
        self.max_pages = max(1, int(max_pages))
        self.max_detail_fetches = max(0, int(max_detail_fetches))
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _becasa_headers(settings)
        ref_date = date.today()

        try:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                headers=headers,
            ) as client:
                wp_candidates: list[dict[str, Any]] = []
                seen_wp_ids: set[str] = set()
                total_pages = 1

                for page in range(1, self.max_pages + 1):
                    resp = client.get(
                        self.catalog_url,
                        params={"per_page": 100, "lang": "es", "page": page},
                    )
                    if not resp.is_success:
                        logger.warning(
                            "BeCasaConnector catalog page %d returned HTTP %d.",
                            page,
                            resp.status_code,
                        )
                        if page == 1:
                            return []
                        break

                    header_total = _as_int(resp.headers.get("X-WP-TotalPages"))
                    if header_total is not None and header_total >= 1:
                        total_pages = min(header_total, self.max_pages)

                    page_payload = resp.json()
                    if not isinstance(page_payload, list) or not page_payload:
                        break

                    for wp_item in page_payload:
                        if not _is_candidate_wp_item(wp_item):
                            continue
                        raw_id = wp_item.get("id")
                        if (
                            raw_id is None
                            or isinstance(raw_id, (bool, dict, list))
                            or not str(raw_id).strip()
                        ):
                            continue
                        sub_id = str(raw_id).strip()
                        if sub_id in seen_wp_ids:
                            continue
                        seen_wp_ids.add(sub_id)
                        wp_candidates.append(wp_item)

                    if page >= total_pages:
                        break

                listings: list[RawListing] = []
                seen_listing_ids: set[str] = set()
                fetches_done = 0

                for wp_item in wp_candidates:
                    if fetches_done >= self.max_detail_fetches:
                        break
                    sub_id = str(wp_item["id"]).strip()
                    fetches_done += 1
                    detail_url = _format_detail_url(self.detail_url_template, sub_id)
                    try:
                        det_resp = client.get(
                            detail_url,
                            params={"date": ref_date.isoformat()},
                        )
                        if not det_resp.is_success:
                            continue
                        det_payload = det_resp.json()
                    except (httpx.HTTPError, ValueError) as exc:
                        logger.debug(
                            "BeCasaConnector contratacion failed for %s: %s",
                            sub_id,
                            exc,
                        )
                        continue

                    listing = parse_becasa_contratacion_item(
                        det_payload,
                        wp_item=wp_item,
                        ref_date=ref_date,
                    )
                    if listing is None or listing.external_id in seen_listing_ids:
                        continue
                    seen_listing_ids.add(listing.external_id)
                    listings.append(listing)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("BeCasaConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in BeCasaConnector: %s", exc)
            return []

        if enabled_profiles:
            filtered = [
                listing
                for listing in listings
                if any(_matches_profile(listing, prof) for prof in enabled_profiles)
            ]
        else:
            filtered = listings

        logger.info(
            "BeCasaConnector fetched %d/%d Madrid listings (from %d catalog candidates).",
            len(filtered),
            len(listings),
            len(wp_candidates),
        )
        return filtered

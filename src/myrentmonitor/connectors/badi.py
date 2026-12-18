"""Direct JSON API connector for Badi listings (rooms & entire apartments) in Madrid.

Badi's public web application (`badi.com`) embeds an anonymous guest Bearer token
in `window.$REACTBASE_STATE.Auth` and queries its JSON REST API:
- Search (paginated by cursor `token`): ``GET https://api.badiapp.com/v1/application/search/rooms``
- Listing detail: ``GET https://api.badiapp.com/v1/application/rooms/{room_id}``

This connector uses those JSON endpoints directly (no HTML card scraping) and
supports both shared rooms (``place_type`` 1 / 3) and entire apartments
(``place_type`` 2).
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import date
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_price,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

_BADI_BASE_URL = "https://badi.com"
_BADI_BOOTSTRAP_URL = "https://badi.com/es/s/Madrid--Espa%C3%B1a"
_BADI_API_URL = "https://api.badiapp.com/v1/application/search/rooms"
_BADI_ROOM_DETAIL_URL = "https://api.badiapp.com/v1/application/rooms/{room_id}"
_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_PAGES = 3
_DEFAULT_MAX_DETAIL_FETCHES = 60

# Bounding box covering Madrid capital and metropolitan ring (including Alcalá de Henares).
_MADRID_BOUNDS_PARAMS: dict[str, Any] = {
    "bounds[ne][lat]": 40.5800,
    "bounds[ne][lng]": -3.3200,
    "bounds[sw][lat]": 40.2500,
    "bounds[sw][lng]": -3.9200,
}

_ANTIBOT_MARKERS = (
    "captcha",
    "cf-browser-verification",
    "just a moment...",
    "verify you are human",
    "datadome",
    "perimeterx",
    "access denied",
    "attention required! | cloudflare",
)

_REACTBASE_MARKER = "window.$REACTBASE_STATE"

_ENTIRE_SUBHEADING_RE = re.compile(
    r"\b(?:alojamiento\s+entero|entire\s+(?:place|property|home|flat|apartment)|piso\s+entero)\b",
    re.IGNORECASE,
)
_ROOMMATES_SUBHEADING_RE = re.compile(
    r"(\d{1,2})\s*(?:companer[oa]s?|flatmates?|roommates?)",
    re.IGNORECASE,
)
_STRIKETHROUGH_RE = re.compile(r"[\u0336\u0335\u0334]")

_BADI_MONTHS: dict[str, int] = {
    "jan": 1, "ene": 1, "enero": 1, "january": 1,
    "feb": 2, "febrero": 2, "february": 2,
    "mar": 3, "marzo": 3, "march": 3,
    "apr": 4, "abr": 4, "abril": 4, "april": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "junio": 6, "june": 6,
    "jul": 7, "julio": 7, "july": 7,
    "aug": 8, "ago": 8, "agosto": 8, "august": 8,
    "sep": 9, "sept": 9, "septiembre": 9, "september": 9,
    "oct": 10, "octubre": 10, "october": 10,
    "nov": 11, "noviembre": 11, "november": 11,
    "dec": 12, "dic": 12, "diciembre": 12, "december": 12,
}


def _parse_badi_date(value: Any) -> date | None:
    """Parse Badi `available_from` strings (ISO or card labels like 'Desde 17 Dec 2026')."""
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

    lowered = strip_accents(cleaned)
    if any(tok in lowered for tok in ("disponible ahora", "available now", "inmediat")):
        return date.today()

    label_match = re.search(
        r"(\d{1,2})\s+(?:de\s+)?([a-z]{3,10})(?:\s+(?:de\s+)?(\d{4}))?",
        lowered,
    )
    if label_match:
        day = int(label_match.group(1))
        month = _BADI_MONTHS.get(label_match.group(2))
        year = int(label_match.group(3)) if label_match.group(3) else date.today().year
        if month is not None:
            try:
                return date(year, month, day)
            except ValueError:
                return None

    return None


def _is_blocked_response(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    sample = body[:4000].lower()
    return any(marker in sample for marker in _ANTIBOT_MARKERS)


def _polite_headers(settings: Settings, accept: str) -> dict[str, str]:
    return {
        "User-Agent": settings.user_agent,
        "Accept": accept,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            num = float(cleaned.replace(",", "."))
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def _as_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if math.isfinite(value) and value >= 0:
            return int(value)
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.isdigit():
            return int(cleaned)
    return None


def extract_badi_guest_token(html: str) -> tuple[str | None, float | None]:
    """Extract the anonymous guest Bearer token and expiry timestamp (seconds) from Badi HTML."""
    if not html:
        return None, None

    idx = html.find(_REACTBASE_MARKER)
    if idx == -1:
        return None, None

    brace_start = html.find("{", idx)
    if brace_start == -1:
        return None, None

    decoder = json.JSONDecoder()
    try:
        state, _ = decoder.raw_decode(html, brace_start)
    except (json.JSONDecodeError, ValueError):
        return None, None

    if not isinstance(state, dict):
        return None, None

    auth = state.get("Auth")
    if not isinstance(auth, dict):
        return None, None

    raw_token = auth.get("access_token")
    token = raw_token.strip() if isinstance(raw_token, str) and raw_token.strip() else None
    if not token:
        return None, None

    expires_at: float | None = None
    exp_raw = _as_finite_float(auth.get("expirationTime"))
    if exp_raw is not None and exp_raw > 0:
        # Badi stores expirationTime in milliseconds since epoch.
        expires_at = exp_raw / 1000.0 if exp_raw > 1e12 else exp_raw

    return token, expires_at


def _collect_detail_amenity_tokens(detail: dict[str, Any]) -> set[str]:
    """Collect normalized amenity labels and icons from `flat_amenities` and `room_amenities`."""
    tokens: set[str] = set()
    for field in ("flat_amenities", "room_amenities"):
        block = detail.get(field)
        if not isinstance(block, dict):
            continue
        elements = block.get("elements")
        if not isinstance(elements, list):
            continue
        for entry in elements:
            if not isinstance(entry, dict):
                continue
            for key in ("icon", "content"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    tokens.add(strip_accents(val).strip())
    return tokens


def _extract_detail_images(detail: dict[str, Any], limit: int = 8) -> list[str]:
    """Extract high-resolution image URLs from a Badi room detail payload."""
    pictures = detail.get("pictures")
    if not isinstance(pictures, list):
        return []

    raw_urls: list[str] = []
    for pic in pictures:
        if isinstance(pic, str):
            raw_urls.append(pic)
            continue
        if not isinstance(pic, dict):
            continue
        for key in ("width_1080_url", "width_500_url", "original_url", "url"):
            val = pic.get(key)
            if isinstance(val, str) and val.strip():
                raw_urls.append(val.strip())
                break

    return normalize_image_urls(raw_urls, base_url=_BADI_BASE_URL, limit=limit)


def _extract_detail_price(detail: dict[str, Any]) -> float | None:
    monthly = detail.get("monthly_prices")
    if isinstance(monthly, dict):
        current = _as_finite_float(monthly.get("current"))
        if current is not None and current > 0:
            return current

    prices_attrs = detail.get("prices_attributes")
    if isinstance(prices_attrs, list):
        for entry in prices_attrs:
            if isinstance(entry, dict):
                price = _as_finite_float(entry.get("price"))
                if price is not None and price > 0:
                    return price

    price_details = detail.get("price_details")
    if isinstance(price_details, dict):
        for group in price_details.get("elements") or []:
            if not isinstance(group, dict):
                continue
            for sub in group.get("elements") or []:
                if isinstance(sub, dict) and isinstance(sub.get("content"), str):
                    parsed = extract_price(sub["content"])
                    if parsed is not None and parsed > 0:
                        return parsed

    return None


def _classify_badi_property_type(
    place_type: int | None,
    double_bedrooms: int | None,
    single_bedrooms: int | None,
    title: str,
    description: str,
) -> tuple[PropertyTypeLiteral, bool]:
    """Return `(property_type, is_shared)` from Badi's structured `place_type` and bedroom counts."""
    # place_type: 1 = private room, 2 = entire place, 3 = shared room.
    if place_type in (1, 3):
        return "room", True

    if place_type == 2:
        has_bedroom_info = double_bedrooms is not None or single_bedrooms is not None
        total_bedrooms = (double_bedrooms or 0) + (single_bedrooms or 0)
        combined = f"{title} {description}".strip()
        if re.search(r"\b(?:estudio|studio|loft)\b", strip_accents(combined)):
            if not has_bedroom_info or total_bedrooms <= 1:
                return "studio", False
        if has_bedroom_info:
            if total_bedrooms == 0:
                return "studio", False
            if total_bedrooms == 1:
                return "1br", False
            if total_bedrooms == 2:
                return "2br", False
            return "other", False
        inferred = normalize_property_type(title)
        return (inferred if inferred != "room" else "other"), False

    inferred = normalize_property_type(title)
    return inferred, (inferred == "room")


def parse_badi_room_detail(
    detail: dict[str, Any], default_zone: str = "Madrid"
) -> RawListing | None:
    """Parse a `/v1/application/rooms/{id}` JSON response into a `RawListing`."""
    if not isinstance(detail, dict):
        return None

    raw_id = detail.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = _extract_detail_price(detail)
    if price is None or price <= 0:
        return None

    place_type = _as_non_negative_int(detail.get("place_type"))
    double_bedrooms = _as_non_negative_int(detail.get("double_bedrooms"))
    single_bedrooms = _as_non_negative_int(detail.get("single_bedrooms"))

    raw_title = str(detail.get("title") or "").strip()
    raw_description = str(detail.get("description") or "").strip()

    property_type, is_shared = _classify_badi_property_type(
        place_type=place_type,
        double_bedrooms=double_bedrooms,
        single_bedrooms=single_bedrooms,
        title=raw_title,
        description=raw_description,
    )

    address = (
        str(detail.get("display_address") or detail.get("address") or "").strip()
        or None
    )
    street = str(detail.get("street") or "").strip()
    city = str(detail.get("city") or "").strip()
    postal_code = str(detail.get("postal_code") or "").strip()

    zone_hint = " ".join(
        part
        for part in (address or "", street, city, raw_title, raw_description[:300])
        if part
    )
    zone, municipality = infer_zone_and_municipality(
        zone_hint, fallback_zone=city or default_zone
    )

    default_title = (
        f"Habitación en {zone}" if is_shared else f"Piso completo en {zone}"
    )
    title = raw_title or default_title

    # Append structured commercial terms (bills, agency fee, stay limits) so downstream
    # heuristic and Gemini evaluators see them reliably.
    desc_parts: list[str] = []
    if raw_description:
        desc_parts.append(raw_description)

    prices_attrs = detail.get("prices_attributes")
    first_price_attr = (
        prices_attrs[0]
        if isinstance(prices_attrs, list) and prices_attrs and isinstance(prices_attrs[0], dict)
        else {}
    )
    bills_included = first_price_attr.get("bills_included")
    if bills_included is True:
        desc_parts.append("Gastos incluidos.")
    elif bills_included is False:
        desc_parts.append("Gastos no incluidos.")

    agency_fee = str(first_price_attr.get("agency_fee") or "").strip().lower()
    if agency_fee in ("yes", "true", "si", "sí"):
        desc_parts.append("Comisión de agencia: sí.")
    elif agency_fee in ("no", "false"):
        desc_parts.append("Sin comisión de agencia.")

    min_days = _as_non_negative_int(detail.get("min_days"))
    max_days = _as_non_negative_int(detail.get("max_days"))
    if max_days is not None and 0 < max_days <= 330:
        months = max(1, round(max_days / 30))
        desc_parts.append(f"Estancia temporal: máximo {months} meses ({max_days} días).")
    elif min_days is not None and min_days > 0:
        desc_parts.append(f"Estancia mínima: {min_days} días.")

    if postal_code:
        desc_parts.append(f"CP {postal_code}.")

    full_description = " ".join(desc_parts).strip()

    # Surface area: entire places store m² in `flat_size`; rooms store room m² in `size`.
    room_size = _as_finite_float(detail.get("size"))
    flat_size = _as_finite_float(detail.get("flat_size"))
    size_sqm: float | None = None
    if not is_shared:
        if flat_size is not None and flat_size > 0:
            size_sqm = flat_size
        elif room_size is not None and room_size > 0:
            size_sqm = room_size
    else:
        if room_size is not None and room_size > 0:
            size_sqm = room_size
        else:
            size_sqm = extract_sqm(raw_description)

    latitude = _as_finite_float(detail.get("latitude"))
    longitude = _as_finite_float(detail.get("longitude"))

    rooms_count: int | None = None
    if is_shared:
        rooms_count = 1
    elif double_bedrooms is not None or single_bedrooms is not None:
        rooms_count = (double_bedrooms or 0) + (single_bedrooms or 0)

    baths = _as_non_negative_int(detail.get("bathrooms"))
    toilets = _as_non_negative_int(detail.get("toilets"))
    bathrooms_count: int | None = None
    if baths is not None or toilets is not None:
        total_baths = (baths or 0) + (toilets or 0)
        if total_baths > 0:
            bathrooms_count = total_baths

    attrs = extract_rental_attributes(title, full_description, property_type)
    amenity_tokens = _collect_detail_amenity_tokens(detail)

    max_roommates: int | None = None
    if is_shared:
        male = _as_non_negative_int(detail.get("male_tenants")) or 0
        female = _as_non_negative_int(detail.get("female_tenants")) or 0
        non_binary = _as_non_negative_int(detail.get("non_binary_tenants")) or 0
        current_tenants = male + female + non_binary
        tenants_num = _as_non_negative_int(detail.get("tenants_number")) or 0
        if current_tenants > 0:
            max_roommates = current_tenants
        elif tenants_num > 0:
            max_roommates = tenants_num
        elif double_bedrooms is not None or single_bedrooms is not None:
            total_beds = (double_bedrooms or 0) + (single_bedrooms or 0)
            if total_beds > 0:
                max_roommates = total_beds
        else:
            max_roommates = attrs["max_roommates"]  # type: ignore[assignment]

    has_elevator: bool | None = (
        detail["lift"] if isinstance(detail.get("lift"), bool) else None
    )
    if has_elevator is None and any(
        tok in amenity_tokens for tok in ("elevator", "lift", "ascensor")
    ):
        has_elevator = True

    is_furnished: bool | None = None
    if any(
        tok in amenity_tokens
        for tok in (
            "furnished",
            "entire_place_furnished",
            "amueblado",
            "amueblada",
        )
    ):
        is_furnished = True

    has_private_bathroom: bool | None = None
    if not is_shared:
        has_private_bathroom = True
    elif any(
        tok in amenity_tokens
        for tok in (
            "private_bathroom",
            "private bathroom",
            "bano privado",
            "ensuite",
            "en_suite",
        )
    ):
        has_private_bathroom = True
    else:
        has_private_bathroom = attrs["has_private_bathroom"]  # type: ignore[assignment]

    has_terrace: bool | None = None
    if any(
        tok in amenity_tokens
        for tok in ("terrace", "terraza", "balcony", "balcon", "patio")
    ):
        has_terrace = True
    else:
        has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

    image_urls = _extract_detail_images(detail, limit=8)
    available_from = _parse_badi_date(detail.get("available_from"))
    url = f"{_BADI_BASE_URL}/es/rooms/{external_id}"

    return RawListing(
        external_id=external_id,
        source="badi",
        url=url,
        title=title[:500],
        description=full_description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=address,
        latitude=latitude,
        longitude=longitude,
        price=price,
        size_sqm=size_sqm,
        rooms=rooms_count,
        bathrooms=bathrooms_count,
        has_elevator=has_elevator,
        is_furnished=is_furnished,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=has_private_bathroom,
        has_terrace=has_terrace,
        available_from=available_from,
    )


def _extract_card_price(attrs: dict[str, Any]) -> float | None:
    marker = attrs.get("marker")
    if isinstance(marker, dict):
        label = marker.get("label")
        if isinstance(label, dict) and isinstance(label.get("content"), str):
            parsed = extract_price(label["content"])
            if parsed is not None and parsed > 0:
                return parsed

    extra_info = attrs.get("extra_info")
    if isinstance(extra_info, list):
        for entry in extra_info:
            if not isinstance(entry, dict):
                continue
            body = entry.get("body")
            if isinstance(body, dict) and isinstance(body.get("content"), str):
                # Strip strikethrough old price (e.g. "8̶0̶5̶ ̶€̶ 711 €/mes") and take the last price.
                raw_text = body["content"]
                tokens = raw_text.split()
                non_struck = " ".join(
                    tok for tok in tokens if not _STRIKETHROUGH_RE.search(tok)
                )
                parsed = extract_price(non_struck or raw_text)
                if parsed is not None and parsed > 0:
                    return parsed
    return None


def parse_badi_search_card(
    card: dict[str, Any], default_zone: str = "Madrid"
) -> RawListing | None:
    """Parse a single `room_card` from `/v1/application/search/rooms` into a `RawListing`."""
    if not isinstance(card, dict) or card.get("type") != "room_card":
        return None
    attrs = card.get("attributes")
    if not isinstance(attrs, dict):
        return None

    raw_id = attrs.get("room_id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = _extract_card_price(attrs)
    if price is None or price <= 0:
        return None

    headline_obj = attrs.get("headline")
    raw_title = (
        str(headline_obj.get("content") or "").strip()
        if isinstance(headline_obj, dict)
        else ""
    )
    subheading_obj = attrs.get("subheading")
    subheading = (
        str(subheading_obj.get("content") or "").strip()
        if isinstance(subheading_obj, dict)
        else ""
    )

    is_entire = bool(_ENTIRE_SUBHEADING_RE.search(strip_accents(subheading)))
    is_shared = not is_entire
    if is_entire:
        inferred = normalize_property_type(f"{raw_title} {subheading}")
        property_type: PropertyTypeLiteral = (
            inferred if inferred != "room" else "other"
        )
    else:
        property_type = "room"

    marker = attrs.get("marker") if isinstance(attrs.get("marker"), dict) else {}
    latitude = _as_finite_float(marker.get("lat"))
    longitude = _as_finite_float(marker.get("lng"))

    zone, municipality = infer_zone_and_municipality(
        f"{raw_title} {subheading}", fallback_zone=default_zone
    )
    title = raw_title or (
        f"Habitación en {zone}" if is_shared else f"Piso completo en {zone}"
    )

    size_sqm = extract_sqm(subheading) or extract_sqm(raw_title)

    max_roommates: int | None = None
    if is_shared:
        rm_match = _ROOMMATES_SUBHEADING_RE.search(strip_accents(subheading))
        if rm_match:
            max_roommates = int(rm_match.group(1))

    pictures = attrs.get("pictures")
    raw_urls: list[str] = []
    if isinstance(pictures, dict) and isinstance(pictures.get("items"), list):
        for item in pictures["items"]:
            if isinstance(item, dict) and isinstance(item.get("url"), str):
                raw_urls.append(item["url"])
    image_urls = normalize_image_urls(raw_urls, base_url=_BADI_BASE_URL, limit=8)

    label_texts = [
        str(lbl.get("content") or "").strip()
        for lbl in (attrs.get("labels") or [])
        if isinstance(lbl, dict) and str(lbl.get("content") or "").strip()
    ]
    available_from: date | None = None
    for lbl in label_texts:
        parsed_avail = _parse_badi_date(lbl)
        if parsed_avail is not None:
            available_from = parsed_avail
            break
    description = " · ".join(part for part in (subheading, *label_texts) if part)
    rental_attrs = extract_rental_attributes(title, description, property_type)

    return RawListing(
        external_id=external_id,
        source="badi",
        url=f"{_BADI_BASE_URL}/es/rooms/{external_id}",
        title=title[:500],
        description=description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        latitude=latitude,
        longitude=longitude,
        price=price,
        size_sqm=size_sqm,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=(
            True if not is_shared else rental_attrs["has_private_bathroom"]  # type: ignore[arg-type]
        ),
        has_terrace=rental_attrs["has_terrace"],  # type: ignore[arg-type]
        available_from=available_from,
    )


def parse_badi_search_response(
    payload: Any, default_zone: str = "Madrid"
) -> tuple[list[RawListing], str | None]:
    """Parse a `/v1/application/search/rooms` JSON payload into `(listings, next_token)`."""
    if not isinstance(payload, dict):
        return [], None

    data = payload.get("data")
    if not isinstance(data, dict):
        return [], None

    results = data.get("results")
    if not isinstance(results, list):
        return [], None

    next_token_raw = data.get("next_token")
    next_token = (
        next_token_raw.strip()
        if isinstance(next_token_raw, str) and next_token_raw.strip()
        else None
    )

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for card in results:
        parsed = parse_badi_search_card(card, default_zone=default_zone)
        if parsed is None or parsed.external_id in seen_ids:
            continue
        seen_ids.add(parsed.external_id)
        listings.append(parsed)

    return listings, next_token


class BadiConnector(BaseConnector):
    """Direct JSON API connector for Badi rooms and entire apartments in Madrid."""

    name = "badi"

    def __init__(
        self,
        bootstrap_url: str = _BADI_BOOTSTRAP_URL,
        api_url: str = _BADI_API_URL,
        detail_url_template: str = _BADI_ROOM_DETAIL_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        fetch_details: bool = True,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
    ) -> None:
        self.bootstrap_url = bootstrap_url
        self.api_url = api_url
        self.detail_url_template = detail_url_template
        self.timeout = timeout
        self.max_pages = max(1, int(max_pages))
        self.fetch_details = fetch_details
        self.max_detail_fetches = max(0, int(max_detail_fetches))
        self._cached_token: str | None = None
        self._token_expires_at: float | None = None

    def is_configured(self, settings: Settings) -> bool:
        return True

    def _get_guest_token(
        self,
        client: httpx.Client,
        settings: Settings,
        *,
        force_refresh: bool = False,
    ) -> str | None:
        now = time.time()
        if (
            not force_refresh
            and self._cached_token
            and (self._token_expires_at is None or self._token_expires_at > now + 300)
        ):
            return self._cached_token

        resp = client.get(
            self.bootstrap_url,
            headers=_polite_headers(
                settings,
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            ),
        )
        if _is_blocked_response(resp.status_code, resp.text):
            logger.warning(
                "BadiConnector bootstrap blocked (HTTP %d / anti-bot).",
                resp.status_code,
            )
            return None
        resp.raise_for_status()

        token, expires_at = extract_badi_guest_token(resp.text)
        if not token:
            logger.warning(
                "BadiConnector could not find guest access_token in bootstrap page."
            )
            return None

        self._cached_token = token
        self._token_expires_at = expires_at
        return token

    def _fetch_search_page(
        self,
        client: httpx.Client,
        settings: Settings,
        token: str,
        cursor_token: str | None = None,
    ) -> httpx.Response:
        params: dict[str, Any] = dict(_MADRID_BOUNDS_PARAMS)
        if cursor_token:
            params["token"] = cursor_token

        headers = {
            **_polite_headers(settings, "application/json, text/plain, */*"),
            "Authorization": f"Bearer {token}",
        }
        return client.get(self.api_url, params=params, headers=headers)

    def _fetch_room_detail(
        self,
        client: httpx.Client,
        settings: Settings,
        token: str,
        room_id: str,
    ) -> RawListing | None:
        url = self.detail_url_template.format(room_id=room_id)
        headers = {
            **_polite_headers(settings, "application/json, text/plain, */*"),
            "Authorization": f"Bearer {token}",
        }
        try:
            resp = client.get(url, headers=headers)
            if not resp.is_success:
                return None
            return parse_badi_room_detail(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("BadiConnector detail fetch failed for room %s: %s", room_id, exc)
            return None

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not any(s.enabled for s in searches):
            return []

        try:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
            ) as client:
                token = self._get_guest_token(client, settings)
                if not token:
                    return []

                cards_by_id: dict[str, RawListing] = {}
                cursor: str | None = None
                seen_cursors: set[str] = set()

                for page_idx in range(self.max_pages):
                    resp = self._fetch_search_page(client, settings, token, cursor)

                    # Refresh guest token once if expired / rejected on first attempt.
                    if resp.status_code == 401 and page_idx == 0:
                        refreshed = self._get_guest_token(
                            client, settings, force_refresh=True
                        )
                        if not refreshed:
                            return []
                        token = refreshed
                        resp = self._fetch_search_page(client, settings, token, cursor)

                    if _is_blocked_response(resp.status_code, resp.text):
                        logger.warning(
                            "BadiConnector search API blocked (HTTP %d).",
                            resp.status_code,
                        )
                        break

                    if not resp.is_success:
                        logger.warning(
                            "BadiConnector search API returned HTTP %d on page %d.",
                            resp.status_code,
                            page_idx + 1,
                        )
                        break

                    page_listings, next_cursor = parse_badi_search_response(resp.json())
                    if not page_listings:
                        break

                    for item in page_listings:
                        cards_by_id.setdefault(item.external_id, item)

                    if not next_cursor or next_cursor in seen_cursors:
                        break
                    seen_cursors.add(next_cursor)
                    cursor = next_cursor

                if not cards_by_id:
                    return []

                if not self.fetch_details or self.max_detail_fetches <= 0:
                    listings = list(cards_by_id.values())
                    logger.info(
                        "BadiConnector fetched %d listings from search API (cards only).",
                        len(listings),
                    )
                    return listings

                enriched: list[RawListing] = []
                detail_attempts = 0
                for room_id, card_listing in cards_by_id.items():
                    if detail_attempts < self.max_detail_fetches:
                        detail_attempts += 1
                        detailed = self._fetch_room_detail(
                            client, settings, token, room_id
                        )
                        enriched.append(detailed if detailed is not None else card_listing)
                    else:
                        enriched.append(card_listing)

                logger.info(
                    "BadiConnector fetched %d listings (%d detail requests).",
                    len(enriched),
                    detail_attempts,
                )
                return enriched
        except httpx.HTTPError as exc:
            logger.warning("BadiConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in BadiConnector: %s", exc)
            return []

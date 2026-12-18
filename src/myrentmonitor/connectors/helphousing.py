"""Direct JSON search API connector for helpHousing rooms and flats in Madrid."""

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
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

HELPHOUSING_BASE_URL = "https://www.helphousing.com"
HELPHOUSING_SEARCH_API_URL = "https://www.helphousing.com/api/search"
HELPHOUSING_FALLBACK_URL = "https://www.helphousing.com/search?city=madrid"

_DEFAULT_TIMEOUT = 25.0

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_ELEVATOR_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+ascensor(?:es)?|no\s+elevator|without\s+elevator)\b", re.IGNORECASE
)
_ELEVATOR_POSITIVE_RE = re.compile(
    r"\b(?:(?:con\s+)?ascensor(?:es)?|elevators?)\b", re.IGNORECASE
)
_UNFURNISHED_RE = re.compile(
    r"\b(?:unfurnished|sin\s+amueblar|no\s+amueblad[oa]s?|not\s+furnished)\b",
    re.IGNORECASE,
)
_FURNISHED_RE = re.compile(r"\b(?:furnished|amueblad[oa]s?)\b", re.IGNORECASE)
_TERRACE_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+(?:terraza|balcon)|no\s+(?:tiene\s+)?(?:terrace|balcony|terraza|balcon)|without\s+(?:terrace|balcony))\b",
    re.IGNORECASE,
)
_TERRACE_SERVICE_RE = re.compile(
    r"\b(?:terrazas?|balcon(?:es)?|terraces?|balcon(?:y|ies))\b", re.IGNORECASE
)
_PRIVATE_BATH_NEGATIVE_RE = re.compile(
    r"\b(?:bano\s+compartido|aseo\s+compartido|shared\s+bath(?:room)?|sin\s+bano\s+privado)\b",
    re.IGNORECASE,
)
_PRIVATE_BATH_SERVICE_RE = re.compile(
    r"\b(?:private[\s_]+bathroom|bano\s+privado)\b", re.IGNORECASE
)
_SQM_NUM_RE = re.compile(r"([+-]?\d{1,4}(?:[.,]\d{1,2})?)")

_NON_MADRID_AREAS: tuple[str, ...] = (
    "barcelona",
    "eixample",
    "gracia",
    "sant cugat",
    "hospitalet",
    "badalona",
    "valencia",
    "ruzafa",
    "sevilla",
    "malaga",
    "bilbao",
    "vizcaya",
    "bizkaia",
    "barakaldo",
    "zaragoza",
    "alicante",
    "murcia",
    "granada",
    "cordoba",
    "milan",
    "milano",
    "florence",
    "firenze",
    "guadalajara",
    "alovera",
)
_NON_MADRID_ADDRESS_RE = re.compile(
    r"(?<!calle\s)(?<!calle\sde\s)(?<!c/\s)(?<!avenida\s)(?<!avenida\sde\s)"
    r"(?<!avda\s)(?<!avda\.\s)(?<!paseo\s)(?<!paseo\sde\s)(?<!plaza\s)(?<!plaza\sde\s)"
    r"\b(?:"
    + "|".join(re.escape(city) for city in _NON_MADRID_AREAS)
    + r")\b"
)
_STREET_MADRID_RE = re.compile(
    r"\b(?:calle|c/|avenida|avda\.?|paseo|plaza|ronda|glorieta|travesia|camino)\s+(?:de\s+)?madrid\b"
)

# Barrio aliases mapped to accent-free canonical Madrid capital districts.
_HELPHOUSING_BARRIO_DISTRICTS: dict[str, str] = {
    # Centro
    "opera": "Centro",
    "sol": "Centro",
    "sol-gran via": "Centro",
    "gran via": "Centro",
    "austrias": "Centro",
    "huertas": "Centro",
    "justicia": "Centro",
    "universidad": "Centro",
    "palacio": "Centro",
    "cortes": "Centro",
    "embajadores": "Centro",
    "letras": "Centro",
    "malasana": "Centro",
    "chueca": "Centro",
    "lavapies": "Centro",
    "la latina": "Centro",
    # Chamberi
    "arapiles": "Chamberi",
    "trafalgar": "Chamberi",
    "almagro": "Chamberi",
    "gaztambide": "Chamberi",
    "rios rosas": "Chamberi",
    "vallehermoso": "Chamberi",
    # Tetuan
    "bellas vistas": "Tetuan",
    "estrecho": "Tetuan",
    "cuatro caminos": "Tetuan",
    "valdeacederas": "Tetuan",
    "berruguete": "Tetuan",
    "castillejos": "Tetuan",
    # Retiro
    "pacifico": "Retiro",
    "jeronimos": "Retiro",
    "ibiza": "Retiro",
    "estrella": "Retiro",
    "nino jesus": "Retiro",
    "adelfas": "Retiro",
    # Salamanca
    "recoletos": "Salamanca",
    "goya": "Salamanca",
    "lista": "Salamanca",
    "castellana": "Salamanca",
    "guindalera": "Salamanca",
    "fuente del berro": "Salamanca",
    # Arganzuela
    "madrid rio": "Arganzuela",
    "imperial": "Arganzuela",
    "acacias": "Arganzuela",
    "chopera": "Arganzuela",
    "delicias": "Arganzuela",
    "legazpi": "Arganzuela",
    "palos de moguer": "Arganzuela",
    # Moncloa-Aravaca
    "arguelles": "Moncloa-Aravaca",
    "ciudad universitaria": "Moncloa-Aravaca",
    # Chamartin
    "prosperidad": "Chamartin",
    "bernabeu": "Chamartin",
    "hispanoamerica": "Chamartin",
    "el viso": "Chamartin",
    "ciudad jardin": "Chamartin",
}

_SORTED_BARRIO_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"\b{re.escape(alias)}\b"), district)
    for alias, district in sorted(
        _HELPHOUSING_BARRIO_DISTRICTS.items(),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
]


def _helphousing_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": HELPHOUSING_FALLBACK_URL,
    }


def build_helphousing_search_payload() -> dict[str, str]:
    """Return the lowercase Madrid search payload required by helpHousing's API."""
    return {"city": "madrid"}


def _as_finite_float(
    value: Any, *, spanish_thousands: bool = False
) -> float | None:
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
        elif spanish_thousands and re.fullmatch(
            r"[+-]?\d{1,3}(?:\.\d{3})+", cleaned
        ):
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


def _parse_helphousing_sqm(value: Any) -> float | None:
    """Parse helpHousing comma-decimal surface strings such as `'8,05'` or `'11,76 m2'`."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) and num > 0 else None
    if isinstance(value, str):
        compact = re.sub(r"^([+-])\s+", r"\1", value.strip())
        match = _SQM_NUM_RE.search(compact)
        if not match:
            return None
        try:
            num = float(match.group(1).replace(",", "."))
        except ValueError:
            return None
        return num if math.isfinite(num) and num > 0 else None
    return None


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


def _clean_html_text(raw: Any) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(str(raw), "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


_PREFERRED_NESTED_DESC_KEYS = (
    "room_description",
    "flat_description",
    "description",
    "flat_neighbourhood",
)


def _flatten_description_parts(value: Any) -> list[str]:
    parts: list[str] = []

    def _collect(node: Any) -> None:
        if isinstance(node, str):
            cleaned = _clean_html_text(node)
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
        elif isinstance(node, dict):
            seen_keys: set[str] = set()
            for pref_key in _PREFERRED_NESTED_DESC_KEYS:
                if pref_key in node:
                    seen_keys.add(pref_key)
                    _collect(node[pref_key])
            for key, inner in node.items():
                if key not in seen_keys:
                    _collect(inner)
        elif isinstance(node, list):
            for entry in node:
                _collect(entry)

    _collect(value)
    return parts


def _extract_localized_description(desc_obj: Any) -> str:
    if isinstance(desc_obj, dict):
        for key in ("es_ES", "es", "en_US", "en"):
            if key in desc_obj:
                parts = _flatten_description_parts(desc_obj.get(key))
                if parts:
                    return " ".join(parts)
        for val in desc_obj.values():
            parts = _flatten_description_parts(val)
            if parts:
                return " ".join(parts)
        return ""
    if isinstance(desc_obj, (str, list)):
        parts = _flatten_description_parts(desc_obj)
        return " ".join(parts)
    return ""


def _collect_services_text(item: dict[str, Any]) -> str:
    tokens: list[str] = []

    def _collect(val: Any) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned:
                tokens.append(cleaned)
        elif isinstance(val, list):
            for entry in val:
                _collect(entry)
        elif isinstance(val, dict):
            for key in ("name", "title", "label", "slug", "value"):
                inner = val.get(key)
                if isinstance(inner, str) and inner.strip():
                    tokens.append(inner.strip())

    for field in ("flat_services", "room_services", "all_services"):
        _collect(item.get(field))

    return strip_accents(" ".join(tokens))


def _collect_image_urls(item: dict[str, Any]) -> list[str]:
    candidates: list[str | None] = []

    def _append_val(val: Any) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned:
                candidates.append(cleaned.replace(" ", "%20"))
        elif isinstance(val, dict):
            for key in ("url", "src", "image", "path"):
                nested = val.get(key)
                if isinstance(nested, str) and nested.strip():
                    candidates.append(nested.strip().replace(" ", "%20"))
                    break
        elif isinstance(val, list):
            for entry in val:
                _append_val(entry)

    _append_val(item.get("preview_image"))
    _append_val(item.get("room_images"))
    _append_val(item.get("flat_images"))

    return normalize_image_urls(candidates, base_url=HELPHOUSING_BASE_URL, limit=8)


def _parse_expenses_description(raw_desc: Any) -> list[str]:
    """Parse helpHousing `flat_expenses_description` entries, ignoring `-` and `Array`."""
    entries: list[str] = []
    if isinstance(raw_desc, str):
        entries = [part.strip() for part in re.split(r"[\r\n;]+", raw_desc) if part.strip()]
    elif isinstance(raw_desc, list):
        entries = [str(part).strip() for part in raw_desc if isinstance(part, str) and part.strip()]

    parsed: list[str] = []
    for entry in entries:
        raw_parts = [part.strip() for part in entry.split("-|-")]
        clean_parts = [
            part
            for part in raw_parts
            if part
            and not re.fullmatch(r"-+", part)
            and part.lower() != "array"
        ]
        if not clean_parts:
            continue
        label = clean_parts[0]
        trailing_amount = (
            _as_finite_float(clean_parts[-1], spanish_thousands=True)
            if len(clean_parts) >= 2
            else None
        )
        if trailing_amount is not None and trailing_amount > 0:
            item_text = f"{label}: {trailing_amount:.0f} €"
        else:
            item_text = label
        if item_text not in parsed:
            parsed.append(item_text)
    return parsed


def _resolve_helphousing_zone(flat_area: str, flat_address: str) -> tuple[str, str]:
    area_clean = strip_accents(flat_area)
    if area_clean:
        for pattern, district in _SORTED_BARRIO_PATTERNS:
            if pattern.search(area_clean):
                return district, "Madrid"
        zone, municipality = infer_zone_and_municipality(
            flat_area, fallback_zone="__UNRESOLVED__"
        )
        if zone != "__UNRESOLVED__":
            return zone, municipality

    combined = strip_accents(f"{flat_area} {flat_address}")
    for pattern, district in _SORTED_BARRIO_PATTERNS:
        if pattern.search(combined):
            return district, "Madrid"

    return infer_zone_and_municipality(
        f"{flat_area} {flat_address}", fallback_zone="Madrid"
    )


def _is_madrid_item(item: dict[str, Any], flat_address: str, flat_area: str) -> bool:
    raw_city = str(item.get("city") or "").strip()
    if raw_city:
        city_lower = strip_accents(raw_city)
        return city_lower.startswith("hm-") or "madrid" in city_lower

    area_norm = strip_accents(flat_area)
    if any(re.search(rf"\b{re.escape(area)}\b", area_norm) for area in _NON_MADRID_AREAS):
        return False

    addr_norm = strip_accents(flat_address)
    if _NON_MADRID_ADDRESS_RE.search(addr_norm):
        return False

    addr_without_street_madrid = _STREET_MADRID_RE.sub("", addr_norm)
    return "madrid" in strip_accents(f"{addr_without_street_madrid} {area_norm}")


def parse_helphousing_item(item: dict[str, Any]) -> RawListing | None:
    """Parse one helpHousing `/api/search` item into a normalized `RawListing`."""
    if not isinstance(item, dict):
        return None

    if item.get("available_item") is False:
        return None

    flat_address = re.sub(r"\s+", " ", str(item.get("flat_address") or "")).strip()
    flat_area = re.sub(r"\s+", " ", str(item.get("flat_area") or "")).strip()
    if not _is_madrid_item(item, flat_address, flat_area):
        return None

    raw_id = item.get("id")
    raw_code = item.get("code")
    if (
        raw_id is not None
        and not isinstance(raw_id, (bool, dict, list))
        and str(raw_id).strip()
    ):
        external_id = str(raw_id).strip()
    elif (
        raw_code is not None
        and not isinstance(raw_code, (bool, dict, list))
        and str(raw_code).strip()
    ):
        external_id = str(raw_code).strip()
    else:
        return None

    price = _as_finite_float(item.get("price_rental"), spanish_thousands=True)
    if price is None or not math.isfinite(price) or price <= 0:
        return None

    code = (
        str(raw_code).strip()
        if raw_code is not None and not isinstance(raw_code, (bool, dict, list))
        else ""
    )
    url = (
        f"{HELPHOUSING_BASE_URL}/accommodation-in-madrid/rooms/{code}"
        if code
        else HELPHOUSING_FALLBACK_URL
    )

    name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()
    raw_type = str(item.get("type") or "").strip().lower()
    rooms_in_flat = _as_int(item.get("rooms_in_flat"))
    if rooms_in_flat is not None and rooms_in_flat < 0:
        rooms_in_flat = None

    if raw_type in ("room", "bed"):
        property_type: PropertyTypeLiteral = "room"
        is_shared = True
    else:
        property_type = normalize_property_type(name, rooms=rooms_in_flat)
        is_shared = property_type == "room"

    zone, municipality = _resolve_helphousing_zone(flat_area, flat_address)

    room_desc = _extract_localized_description(item.get("room_descriptions"))
    flat_desc = _extract_localized_description(item.get("flat_descriptions"))
    desc_parts: list[str] = []
    if is_shared:
        if room_desc:
            desc_parts.append(room_desc)
        if flat_desc and flat_desc not in desc_parts:
            desc_parts.append(flat_desc)
    else:
        if flat_desc:
            desc_parts.append(flat_desc)
        if room_desc and room_desc not in desc_parts:
            desc_parts.append(room_desc)

    expenses_val = _as_finite_float(item.get("flat_expenses"), spanish_thousands=True)
    if expenses_val is not None and expenses_val >= 0:
        if expenses_val == 0:
            desc_parts.append("Gastos incluidos (suministros: 0 €/mes).")
        else:
            expense_line = f"Gastos / suministros aparte: {expenses_val:.0f} €/mes."
            expense_items = _parse_expenses_description(
                item.get("flat_expenses_description")
            )
            if expense_items:
                expense_line = f"{expense_line} ({', '.join(expense_items)})."
            desc_parts.append(expense_line)

    description = " ".join(desc_parts).strip()

    if name:
        title = name
    elif is_shared:
        title = f"Habitación en {flat_area or zone}"
    else:
        title = f"Piso en {flat_area or zone}"

    if is_shared:
        size_sqm = _parse_helphousing_sqm(item.get("room_size")) or extract_sqm(
            room_desc or description
        )
    else:
        size_sqm = _parse_helphousing_sqm(item.get("flat_size")) or extract_sqm(
            flat_desc or description
        )
    if size_sqm is not None and (not math.isfinite(size_sqm) or size_sqm <= 0):
        size_sqm = None

    services_text = _collect_services_text(item)
    combined_norm = strip_accents(f"{title} {description} {services_text}")

    attrs = extract_rental_attributes(title, description, property_type)

    if _PRIVATE_BATH_NEGATIVE_RE.search(combined_norm):
        has_private_bathroom: bool | None = False
    elif _PRIVATE_BATH_SERVICE_RE.search(services_text) or not is_shared:
        has_private_bathroom = True
    else:
        has_private_bathroom = attrs["has_private_bathroom"]  # type: ignore[assignment]

    if _TERRACE_NEGATIVE_RE.search(combined_norm):
        has_terrace: bool | None = False
    elif _TERRACE_SERVICE_RE.search(services_text):
        has_terrace = True
    else:
        has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

    has_elevator: bool | None = None
    if _ELEVATOR_NEGATIVE_RE.search(combined_norm):
        has_elevator = False
    elif _ELEVATOR_POSITIVE_RE.search(combined_norm):
        has_elevator = True

    if _UNFURNISHED_RE.search(combined_norm):
        is_furnished: bool | None = False
    elif _FURNISHED_RE.search(combined_norm) or is_shared:
        is_furnished = True
    else:
        is_furnished = None

    rooms: int | None = 1 if is_shared else rooms_in_flat
    if rooms is not None and rooms < 0:
        rooms = None

    if has_private_bathroom is True:
        bathrooms: int | None = 1
    elif not is_shared:
        bathrooms = _as_int(item.get("flat_bathrooms"))
        if bathrooms is not None and bathrooms < 0:
            bathrooms = None
    else:
        bathrooms = None

    max_roommates: int | None
    if is_shared and rooms_in_flat is not None and rooms_in_flat >= 2:
        max_roommates = rooms_in_flat
    else:
        max_roommates = attrs["max_roommates"]  # type: ignore[assignment]
    if max_roommates is not None and max_roommates < 0:
        max_roommates = None

    latitude = _as_finite_float(item.get("flat_lat"))
    longitude = _as_finite_float(item.get("flat_lon"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    raw_floor = item.get("flat_floor")
    if raw_floor is not None and not isinstance(raw_floor, (bool, dict, list)):
        floor = str(raw_floor).strip() or None
    else:
        floor = None

    address = (flat_address or flat_area or None)
    if address:
        address = address[:500]

    available_from = _parse_iso_date(item.get("available_date"))
    if available_from is None and item.get("available_now") is True:
        available_from = date.today()

    image_urls = _collect_image_urls(item)
    fingerprint = hashlib.sha256(
        f"helphousing:{external_id}".encode("utf-8")
    ).hexdigest()[:32]

    try:
        return RawListing(
            external_id=external_id,
            source="helphousing",
            url=url,
            title=title[:500],
            description=description[:2000],
            property_type=property_type,
            zone=zone,
            municipality=municipality,
            address=address,
            latitude=latitude,
            longitude=longitude,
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
        logger.debug("Skipping malformed helpHousing item %s: %s", external_id, exc)
        return None


def parse_helphousing_response(payload: Any) -> list[RawListing]:
    """Parse helpHousing `/api/search` JSON payload into normalized Madrid `RawListing`s."""
    if not isinstance(payload, dict):
        return []

    raw_items = payload.get("results")
    if not isinstance(raw_items, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        try:
            listing = parse_helphousing_item(item)
        except (ValidationError, ValueError, TypeError) as exc:
            logger.debug("Skipping malformed helpHousing entry: %s", exc)
            continue
        if listing is None or listing.external_id in seen_ids:
            continue
        seen_ids.add(listing.external_id)
        listings.append(listing)

    return listings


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


class HelpHousingConnector(BaseConnector):
    """Direct JSON search API connector for helpHousing Madrid listings."""

    name = "helphousing"

    def __init__(
        self,
        search_url: str = HELPHOUSING_SEARCH_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.search_url = search_url
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _helphousing_headers(settings)
        payload = build_helphousing_search_payload()

        try:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                headers=headers,
            ) as client:
                resp = client.post(self.search_url, json=payload)
                if not resp.is_success:
                    logger.warning(
                        "HelpHousingConnector search returned HTTP %d.",
                        resp.status_code,
                    )
                    return []
                data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("HelpHousingConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in HelpHousingConnector: %s", exc)
            return []

        listings = parse_helphousing_response(data)
        if enabled_profiles:
            filtered = [
                listing
                for listing in listings
                if any(_matches_profile(listing, prof) for prof in enabled_profiles)
            ]
        else:
            filtered = listings

        logger.info(
            "HelpHousingConnector fetched %d/%d Madrid listings.",
            len(filtered),
            len(listings),
        )
        return filtered

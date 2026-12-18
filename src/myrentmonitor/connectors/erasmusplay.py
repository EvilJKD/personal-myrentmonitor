"""Direct JSON API connector for Erasmus Play accommodations in Madrid."""

from __future__ import annotations

import logging
import math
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
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

ERASMUSPLAY_BASE_URL = "https://erasmusplay.com"
ERASMUSPLAY_LIST_API_URL = (
    "https://erasmusplay.com/proxy/back/v1/accommodations/list"
)
ERASMUSPLAY_COUNT_API_URL = (
    "https://erasmusplay.com/proxy/back/v1/accommodations/count"
)

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_PAGES = 5
_DEFAULT_TYPES = ("private_room", "studio", "house")

ERASMUSPLAY_MADRID_DISTRICTS: dict[str, int] = {
    "usera": 1,
    "villaverde": 2,
    "villa de vallecas": 3,
    "puente de vallecas": 4,
    "vallecas": 4,
    "moratalaz": 5,
    "san blas - canillejas": 6,
    "san blas-canillejas": 6,
    "san blas": 6,
    "canillejas": 6,
    "vicalvaro": 7,
    "barajas": 8,
    "hortaleza": 9,
    "carabanchel": 10,
    "latina": 11,
    "moncloa-aravaca": 12,
    "moncloa - aravaca": 12,
    "moncloa": 12,
    "aravaca": 12,
    "centro": 13,
    "fuencarral-el pardo": 14,
    "fuencarral - el pardo": 14,
    "fuencarral": 14,
    "arganzuela": 15,
    "retiro": 16,
    "salamanca": 17,
    "chamartin": 18,
    "tetuan": 19,
    "chamberi": 20,
    "ciudad lineal": 21,
}

_ELEVATOR_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+ascensor|no\s+(?:elevator|lift)|without\s+(?:an?\s+)?(?:elevator|lift))\b",
    re.IGNORECASE,
)
_ELEVATOR_POSITIVE_RE = re.compile(
    r"\b(?:ascensor|elevator|lift)\b",
    re.IGNORECASE,
)
_FURNISHED_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+amueblar|no\s+amueblad[oa]|unfurnished)\b",
    re.IGNORECASE,
)
_FURNISHED_POSITIVE_RE = re.compile(
    r"\b(?:amueblad[oa]|fully\s+furnished|furnished)\b",
    re.IGNORECASE,
)
_TITLE_TYPE_HINT_RE = re.compile(
    r"\b(?:habitacion|room|estudio|studio|loft|piso|apartamento|apartment|casa|house|atico|duplex|residencia|coliving)\b",
    re.IGNORECASE,
)

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _erasmusplay_headers(settings: Settings) -> dict[str, str]:
    """Build polite JSON request headers expected by Erasmus Play's API."""
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{ERASMUSPLAY_BASE_URL}/es/search/madrid.html",
    }


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        cleaned = value.strip().replace(",", ".")
        if not cleaned:
            return None
        try:
            num = float(cleaned)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def _as_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if math.isfinite(value) and value > 0:
            return int(value)
        return None
    if isinstance(value, str) and value.strip().isdigit():
        num = int(value.strip())
        return num if num > 0 else None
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
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _types_for_profile(profile: SearchProfile) -> set[str]:
    """Map a SearchProfile's property_types and living_arrangement to Erasmus Play types."""
    if profile.living_arrangement == "shared":
        selected: set[str] = {"private_room"}
    elif profile.living_arrangement == "entire_place":
        selected = {"studio", "house"}
    else:
        selected = set(_DEFAULT_TYPES)

    if profile.property_types:
        pt_types: set[str] = set()
        for pt in profile.property_types:
            if pt == "room":
                pt_types.add("private_room")
            elif pt == "studio":
                pt_types.add("studio")
            elif pt in ("1br", "2br", "other"):
                pt_types.update({"house", "studio"})
        selected &= pt_types

    return selected


def _build_query_params(
    searches: list[SearchProfile], page: int
) -> dict[str, str]:
    """Build `/accommodations/list` query parameters covering all enabled profiles."""
    params: dict[str, str] = {
        "language": "es",
        "area": "madrid",
        "sort": "newest",
        "page": str(max(1, int(page))),
    }

    enabled = [s for s in searches if s.enabled]
    if not enabled:
        params["type"] = ",".join(_DEFAULT_TYPES)
        return params

    # Type filter: union across enabled profiles; fallback to defaults if empty
    type_union: set[str] = set()
    for prof in enabled:
        type_union.update(_types_for_profile(prof))
    ordered_types = [t for t in _DEFAULT_TYPES if t in type_union]
    params["type"] = ",".join(ordered_types or _DEFAULT_TYPES)

    # Price bounds: only pass if every enabled profile specifies the bound
    if all(p.min_price is not None for p in enabled):
        min_val = min(float(p.min_price) for p in enabled if p.min_price is not None)
        if min_val > 0:
            params["minPrice"] = str(int(min_val))

    if all(p.max_price is not None for p in enabled):
        max_val = max(float(p.max_price) for p in enabled if p.max_price is not None)
        if max_val > 0:
            params["maxPrice"] = str(int(max_val))

    # Districts: only pass if every enabled profile sets zones AND every zone maps to an ID
    if all(p.zones for p in enabled):
        district_ids: set[int] = set()
        all_mapped = True
        for prof in enabled:
            for zone in prof.zones:
                norm = re.sub(r"\s+", " ", strip_accents(zone)).strip()
                dist_id = ERASMUSPLAY_MADRID_DISTRICTS.get(norm)
                if dist_id is None:
                    all_mapped = False
                    break
                district_ids.add(dist_id)
            if not all_mapped:
                break
        if all_mapped and district_ids:
            params["districts"] = ",".join(str(d) for d in sorted(district_ids))

    return params


def _strip_html(raw_html: str) -> str:
    """Convert HTML description fragments into clean readable text."""
    if not raw_html:
        return ""
    prepared = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
    soup = BeautifulSoup(prepared, "html.parser")
    text = soup.get_text("\n", strip=True)
    text = text.strip().strip("'\"")
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_availability_from(raw_avail: Any) -> date | None:
    """Extract the earliest valid move-in `date` from Erasmus Play's availability list."""
    if not isinstance(raw_avail, list):
        return None
    dates: list[date] = []
    for entry in raw_avail:
        if not isinstance(entry, dict):
            continue
        raw_from = entry.get("from")
        if isinstance(raw_from, str) and len(raw_from) >= 10:
            try:
                dates.append(date.fromisoformat(raw_from[:10]))
            except ValueError:
                continue
    return min(dates) if dates else None


def _build_bills_note(item: dict[str, Any]) -> str | None:
    """Summarize utility inclusion from `all_bills` / `bills`."""
    bills_obj = item.get("all_bills") or item.get("bills")
    if not isinstance(bills_obj, dict) or not bills_obj:
        return None

    included: list[str] = []
    excluded: list[str] = []
    labels = {
        "water": "agua",
        "electricity": "luz",
        "gas": "gas",
        "internet": "internet",
        "wifi": "wifi",
    }
    for key, label in labels.items():
        info = bills_obj.get(key)
        if not isinstance(info, dict) or info.get("included") is None:
            continue
        if info.get("included") is True:
            included.append(label)
        elif info.get("included") is False:
            excluded.append(label)

    if included and not excluded:
        return "Gastos incluidos (" + ", ".join(included) + ")."
    if excluded and not included:
        return "Gastos no incluidos (" + ", ".join(excluded) + ")."
    if included and excluded:
        return (
            f"Gastos incluidos: {', '.join(included)}; "
            f"aparte: {', '.join(excluded)}."
        )
    return None


def _classify_property(
    raw_type: str | None,
    bedroom_count: int | None,
    title_hint: str,
) -> tuple[PropertyTypeLiteral, bool]:
    """Map Erasmus Play accommodation `type` and `bedroomCount` to canonical fields."""
    kind = (raw_type or "").strip().lower()
    if kind in ("private_room", "shared_room"):
        return "room", True
    if kind == "studio":
        return "studio", False
    if kind == "house":
        if bedroom_count is not None:
            if bedroom_count == 0:
                return "studio", False
            if bedroom_count == 1:
                return "1br", False
            if bedroom_count == 2:
                return "2br", False
            return "other", False
        inferred = normalize_property_type(title_hint, rooms=None)
        return (inferred if inferred != "room" else "other"), False

    inferred = normalize_property_type(title_hint, rooms=bedroom_count)
    return inferred, (inferred == "room")


def _extract_feature_map(raw_features: Any) -> dict[str, int]:
    """Build `{feature_name: value}` from Erasmus Play's feature object list."""
    result: dict[str, int] = {}
    if not isinstance(raw_features, list):
        return result
    for entry in raw_features:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        val = entry.get("value")
        if isinstance(name, str) and isinstance(val, int) and not isinstance(val, bool):
            result[name.strip().lower()] = val
    return result


def parse_erasmusplay_item(item: dict[str, Any]) -> RawListing | None:
    """Parse one accommodation JSON dict into a normalized `RawListing`."""
    if not isinstance(item, dict):
        return None

    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    if item.get("active") == 0:
        return None

    currency = str(item.get("currency") or item.get("original_currency") or "EUR").strip().upper()
    if currency and currency != "EUR":
        return None

    amount = _as_finite_float(item.get("amount"))
    if amount is None or amount <= 0:
        amount = _as_finite_float(item.get("original_amount"))
    if amount is None or amount <= 0:
        return None

    period = str(item.get("priceperiod") or item.get("original_priceperiod") or "month").strip().lower()
    if period == "week":
        price = round(amount * 4.33, 2)
    elif period == "day":
        price = round(amount * 30.0, 2)
    else:
        price = round(amount, 2)

    bedroom_count = _as_non_negative_int(item.get("bedroomCount"))
    bathroom_count = _as_positive_int(item.get("bathroomCount"))
    raw_type = str(item.get("type") or "").strip().lower()

    raw_address = str(item.get("address") or "").strip().rstrip(",").strip()
    raw_name = str(item.get("name") or "").strip().rstrip(",").strip()
    base_label = raw_name or raw_address or "Madrid"

    desc_obj = item.get("descriptions")
    desc_raw = ""
    if isinstance(desc_obj, dict):
        desc_raw = str(desc_obj.get("text") or "")
    if not desc_raw:
        desc_raw = str(item.get("originaltext") or "")
    clean_body = _strip_html(desc_raw)

    property_type, is_shared = _classify_property(raw_type, bedroom_count, base_label)

    # Rooms: for rooms/studios default to 1 if missing
    if is_shared or property_type == "studio":
        rooms: int | None = bedroom_count if (bedroom_count is not None and bedroom_count > 0) else 1
    else:
        rooms = bedroom_count if (bedroom_count is not None and bedroom_count > 0) else None

    # Surface area
    room_area = _as_finite_float(item.get("roomArea"))
    place_area = _as_finite_float(item.get("placeArea"))
    if is_shared:
        size_sqm = room_area if (room_area and room_area > 0) else (
            place_area if (place_area and place_area > 0) else None
        )
    else:
        size_sqm = place_area if (place_area and place_area > 0) else (
            room_area if (room_area and room_area > 0) else None
        )
    if size_sqm is None and clean_body:
        size_sqm = extract_sqm(clean_body)

    # Location & coordinates
    location_hint = " ".join(part for part in (raw_address, raw_name, clean_body[:300]) if part)
    zone, municipality = infer_zone_and_municipality(location_hint, fallback_zone="Madrid")

    latitude = _as_finite_float(item.get("latitude"))
    longitude = _as_finite_float(item.get("longitude"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    # Feature flags (value: 1 = yes, 0 = no, 2 = unknown)
    feat_map = _extract_feature_map(item.get("features"))
    attrs = extract_rental_attributes(base_label, clean_body, property_type)

    pb_val = feat_map.get("private_bathroom")
    if pb_val == 1:
        has_private_bathroom: bool | None = True
    elif pb_val == 0:
        has_private_bathroom = False
    elif not is_shared:
        has_private_bathroom = True
    else:
        has_private_bathroom = attrs["has_private_bathroom"]  # type: ignore[assignment]

    balcony_val = feat_map.get("balcony")
    garden_val = feat_map.get("garden")
    if balcony_val == 1 or garden_val == 1:
        has_terrace: bool | None = True
    elif balcony_val == 0 and garden_val != 1:
        has_terrace = False
    else:
        has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

    has_elevator: bool | None = None
    if clean_body:
        clean_no_accents = strip_accents(clean_body)
        if _ELEVATOR_NEGATIVE_RE.search(clean_no_accents):
            has_elevator = False
        elif _ELEVATOR_POSITIVE_RE.search(clean_no_accents):
            has_elevator = True

    is_furnished: bool | None = None
    if any(feat_map.get(k) == 1 for k in ("single_bed", "double_bed", "wardrove", "desk")):
        is_furnished = True
    elif clean_body:
        clean_no_accents = strip_accents(clean_body)
        if _FURNISHED_NEGATIVE_RE.search(clean_no_accents):
            is_furnished = False
        elif _FURNISHED_POSITIVE_RE.search(clean_no_accents):
            is_furnished = True

    # Max roommates
    max_roommates: int | None = None
    if is_shared:
        male_t = _as_non_negative_int(item.get("maleTenants")) or 0
        female_t = _as_non_negative_int(item.get("femaleTenants")) or 0
        if male_t + female_t > 0:
            max_roommates = male_t + female_t
        elif bedroom_count is not None and bedroom_count >= 2:
            max_roommates = bedroom_count
        else:
            rm_attr = attrs["max_roommates"]
            max_roommates = int(rm_attr) if isinstance(rm_attr, int) else None

    # Available move-in date
    available_from = _parse_availability_from(item.get("availability"))

    # Descriptive Spanish title
    clean_title_base = re.sub(r"\s+", " ", base_label).strip()
    if _TITLE_TYPE_HINT_RE.search(strip_accents(clean_title_base)):
        title = clean_title_base
    else:
        if raw_type == "shared_room":
            prefix = "Habitación compartida"
        elif property_type == "room":
            prefix = "Habitación privada"
        elif property_type == "studio":
            prefix = "Estudio"
        elif property_type == "1br":
            prefix = "Piso 1 hab."
        elif property_type == "2br":
            prefix = "Piso 2 hab."
        else:
            prefix = "Piso"
        title = f"{prefix} en {clean_title_base}"

    # Structured notes + clean description
    meta_notes: list[str] = []
    bills_note = _build_bills_note(item)
    if bills_note:
        meta_notes.append(bills_note)

    admin_fee = _as_finite_float(item.get("admin_fee"))
    if admin_fee is not None and admin_fee > 0:
        meta_notes.append(f"Gastos de gestión/agencia: {int(round(admin_fee))} €.")

    deposit = _as_finite_float(item.get("deposit"))
    if deposit is not None and deposit > 0:
        meta_notes.append(f"Fianza: {int(round(deposit))} €.")

    min_stay = _as_positive_int(item.get("minStay"))
    max_stay = _as_positive_int(item.get("maxStay"))
    stay_freq = str(item.get("minStayFreq") or "month").strip().lower()
    freq_label = "meses" if stay_freq.startswith("month") else "días"
    if min_stay and max_stay:
        meta_notes.append(f"Estancia: {min_stay}-{max_stay} {freq_label}.")
    elif min_stay:
        meta_notes.append(f"Estancia mínima: {min_stay} {freq_label}.")
    elif max_stay:
        meta_notes.append(f"Estancia máxima: {max_stay} {freq_label}.")

    if item.get("residence") == 1:
        meta_notes.append("Residencia de estudiantes / coliving.")

    provider = str(item.get("provider") or "").strip().strip("’'\"")
    if provider:
        meta_notes.append(f"Proveedor: {provider}.")

    desc_parts = [" ".join(meta_notes)] if meta_notes else []
    if clean_body:
        desc_parts.append(clean_body)
    description = "\n\n".join(part for part in desc_parts if part).strip()

    raw_imgs = item.get("large_images") or item.get("images") or []
    image_urls = normalize_image_urls(
        raw_imgs if isinstance(raw_imgs, list) else [],
        base_url=ERASMUSPLAY_BASE_URL,
        limit=8,
    )

    canonical_url = f"{ERASMUSPLAY_BASE_URL}/es/search/madrid.html?detail={external_id}"

    return RawListing(
        external_id=external_id,
        source="erasmusplay",
        url=canonical_url,
        title=title[:500],
        description=description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=(raw_address or raw_name or None),
        latitude=latitude,
        longitude=longitude,
        price=price,
        size_sqm=size_sqm,
        rooms=rooms,
        bathrooms=bathroom_count,
        has_elevator=has_elevator,
        is_furnished=is_furnished,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=has_private_bathroom,
        has_terrace=has_terrace,
        available_from=available_from,
    )


def parse_erasmusplay_response(
    payload: Any,
) -> tuple[list[RawListing], int]:
    """Parse `/accommodations/list` response JSON into `(listings, total_count)`."""
    if not isinstance(payload, dict):
        return [], 0

    raw_count = payload.get("count")
    total_count = int(raw_count) if isinstance(raw_count, int) and raw_count >= 0 else 0

    accommodations = payload.get("accommodations")
    if not isinstance(accommodations, list):
        return [], total_count

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for item in accommodations:
        parsed = parse_erasmusplay_item(item)
        if parsed is None or parsed.external_id in seen_ids:
            continue
        seen_ids.add(parsed.external_id)
        listings.append(parsed)

    return listings, total_count


class ErasmusPlayConnector(BaseConnector):
    """Direct public JSON API connector for Erasmus Play accommodations in Madrid."""

    name = "erasmusplay"

    def __init__(
        self,
        list_url: str = ERASMUSPLAY_LIST_API_URL,
        max_pages: int = _DEFAULT_MAX_PAGES,
        timeout_seconds: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.list_url = list_url
        self.max_pages = max(1, int(max_pages))
        self.timeout_seconds = timeout_seconds

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        headers = _erasmusplay_headers(settings)
        by_id: dict[str, RawListing] = {}

        try:
            with httpx.Client(
                timeout=self.timeout_seconds,
                follow_redirects=True,
                headers=headers,
            ) as client:
                for page in range(1, self.max_pages + 1):
                    params = _build_query_params(searches, page=page)
                    resp = client.get(self.list_url, params=params)
                    if not resp.is_success:
                        logger.warning(
                            "ErasmusPlayConnector returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    payload = resp.json()
                    raw_items = (
                        payload.get("accommodations")
                        if isinstance(payload, dict)
                        else None
                    )
                    if not isinstance(raw_items, list) or not raw_items:
                        break

                    page_listings, total_count = parse_erasmusplay_response(payload)
                    for listing in page_listings:
                        by_id.setdefault(listing.external_id, listing)

                    if total_count > 0 and len(by_id) >= total_count:
                        break
        except httpx.HTTPError as exc:
            logger.warning("ErasmusPlayConnector HTTP error: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in ErasmusPlayConnector: %s", exc)

        listings = list(by_id.values())
        logger.info(
            "ErasmusPlayConnector fetched %d unique listings.", len(listings)
        )
        return listings

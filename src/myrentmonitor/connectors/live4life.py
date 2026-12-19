"""Direct REST JSON API connector for Live4Life rooms, studios, and flats in Madrid."""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    infer_zone_and_municipality,
    normalize_image_urls,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

LIVE4LIFE_BASE_URL = "https://live4life.com"
LIVE4LIFE_CARDS_API_URL = "https://live4life.com/api/v1/property/cards/"
LIVE4LIFE_MEDIA_PREFIX = "https://live4life.com/media/"

_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_PAGES = 12
_DEFAULT_MAX_ITEMS = 250

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _l4l_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{LIVE4LIFE_BASE_URL}/buscar/madrid",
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


def _parse_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if len(cleaned) < 10:
        return None
    try:
        return date.fromisoformat(cleaned[:10])
    except ValueError:
        return None


def _build_l4l_image_urls(item: dict[str, Any]) -> list[str]:
    media = item.get("media_property")
    if not isinstance(media, list):
        return []
    candidates: list[str] = []
    for entry in media:
        if not isinstance(entry, dict):
            continue
        opt = entry.get("optimized") if isinstance(entry.get("optimized"), dict) else {}
        rel = opt.get("small_webp") or opt.get("opt") or entry.get("image")
        if isinstance(rel, str) and rel.strip():
            path = rel.strip()
            if path.lower().startswith(("http://", "https://")):
                candidates.append(path)
            else:
                candidates.append(f"{LIVE4LIFE_MEDIA_PREFIX}{path.lstrip('/')}")
    return normalize_image_urls(candidates, base_url=LIVE4LIFE_BASE_URL, limit=8)


def _build_l4l_url(type_code: str, slug: str) -> str:
    clean_slug = slug.strip().lstrip("/")
    if not clean_slug:
        return f"{LIVE4LIFE_BASE_URL}/buscar/madrid"
    if type_code == "FR":
        return f"{LIVE4LIFE_BASE_URL}/madrid/habitacion-en-piso-compartido/{clean_slug}"
    if type_code == "ST":
        return f"{LIVE4LIFE_BASE_URL}/madrid/studio/{clean_slug}"
    return f"{LIVE4LIFE_BASE_URL}/madrid/piso/{clean_slug}"


def parse_live4life_item(item: dict[str, Any]) -> RawListing | None:
    """Parse one Live4Life `/api/v1/property/cards/` dict into a normalized `RawListing`."""
    if not isinstance(item, dict):
        return None

    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = _as_finite_float(item.get("price"))
    if price is None or price <= 0:
        return None

    addr = item.get("address") if isinstance(item.get("address"), dict) else {}
    city_raw = str(addr.get("city") or "").strip()
    zone_raw = str(addr.get("zone") or "").strip()
    neighborhood = str(addr.get("neighborhood") or "").strip()
    street = str(addr.get("street") or "").strip()

    city_check = strip_accents(f"{city_raw} {zone_raw}")
    if city_check and "madrid" not in city_check:
        # Allow known Madrid surrounding municipalities if present
        muni_test_zone, muni_test_muni = infer_zone_and_municipality(
            city_check, fallback_zone=""
        )
        if not muni_test_zone and not muni_test_muni:
            return None

    location_hint = " ".join(
        part for part in (neighborhood, street, city_raw, zone_raw) if part
    )
    zone, municipality = infer_zone_and_municipality(
        location_hint, fallback_zone="Madrid"
    )

    type_code = str(item.get("type_property") or "").strip().upper()
    type_display = str(item.get("type_property_display") or "").strip()
    raw_rooms = _as_int(item.get("rooms"))
    if raw_rooms is not None and raw_rooms < 0:
        raw_rooms = None
    bathrooms = _as_int(item.get("bathrooms"))
    if bathrooms is not None and bathrooms < 0:
        bathrooms = None
    raw_sqm = _as_finite_float(item.get("square_meters"))
    if raw_sqm is not None and raw_sqm <= 0:
        raw_sqm = None

    if type_code == "FR" or "habitacion" in strip_accents(type_display):
        property_type: PropertyTypeLiteral = "room"
        is_shared = True
        rooms = 1
        max_roommates = (
            raw_rooms if (raw_rooms is not None and 2 <= raw_rooms <= 15) else None
        )
        # For FR cards, square_meters is the whole flat's area, not the individual room's area.
        size_sqm = None
    elif type_code == "ST" or "estudio" in strip_accents(type_display) or "studio" in strip_accents(type_display):
        property_type = "studio"
        is_shared = False
        rooms = 0
        max_roommates = None
        size_sqm = raw_sqm
    else:
        is_shared = False
        max_roommates = None
        rooms = raw_rooms
        size_sqm = raw_sqm
        if raw_rooms == 0:
            property_type = "studio"
        elif raw_rooms == 1:
            property_type = "1br"
        elif raw_rooms == 2:
            property_type = "2br"
        else:
            property_type = "other"

    latitude = _as_finite_float(addr.get("latitude"))
    longitude = _as_finite_float(addr.get("longitude"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    slug = str(item.get("slug_property") or "").strip()
    url = _build_l4l_url(type_code, slug)

    label_type = type_display or ("Habitación" if is_shared else "Piso")
    place_label = street or neighborhood or zone
    title = f"{label_type} en {place_label}" if place_label else label_type

    desc_parts: list[str] = [f"{label_type} en {neighborhood or zone}."]
    if is_shared and raw_rooms is not None:
        sqm_note = f" ({int(raw_sqm)} m² totales)" if raw_sqm else ""
        desc_parts.append(f"Piso compartido de {raw_rooms} habitaciones{sqm_note}.")
    elif not is_shared and raw_rooms is not None:
        desc_parts.append(f"{raw_rooms} dormitorios, {bathrooms or 1} baño(s).")

    stay_min = _as_int(item.get("stay_min"))
    stay_max = _as_int(item.get("stay_max"))
    if stay_min and stay_min > 0:
        if stay_max and stay_max > 0:
            desc_parts.append(f"Estancia: {stay_min}-{stay_max} meses.")
        else:
            desc_parts.append(f"Estancia mínima: {stay_min} meses.")
    if item.get("is_verified") is True:
        desc_parts.append("Alojamiento verificado por Live4Life.")

    description = " ".join(desc_parts).strip()
    attrs = extract_rental_attributes(title, description, property_type)

    return RawListing(
        external_id=external_id,
        source="live4life",
        url=url,
        title=title[:500],
        description=description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=street[:500] if street else None,
        latitude=latitude,
        longitude=longitude,
        price=round(price, 2),
        size_sqm=size_sqm,
        rooms=rooms,
        bathrooms=bathrooms,
        is_furnished=True,
        image_urls=_build_l4l_image_urls(item),
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=True if not is_shared else attrs["has_private_bathroom"],  # type: ignore[arg-type]
        has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
        available_from=_parse_iso_date(item.get("date_available")),
    )


def parse_live4life_response(payload: Any) -> tuple[list[RawListing], bool, int]:
    """Parse `/api/v1/property/cards/` JSON into `(listings, has_next, count)`."""
    if not isinstance(payload, dict):
        return [], False, 0

    raw_count = payload.get("count")
    count = int(raw_count) if isinstance(raw_count, int) and raw_count >= 0 else 0
    has_next = bool(payload.get("next"))

    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        return [], has_next, count

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for entry in raw_results:
        item = parse_live4life_item(entry)
        if item is None or item.external_id in seen_ids:
            continue
        seen_ids.add(item.external_id)
        listings.append(item)

    return listings, has_next, count


def _matches_profile(listing: RawListing, profile: SearchProfile) -> bool:
    if profile.property_types and listing.property_type not in profile.property_types:
        return False
    if profile.living_arrangement == "shared" and not listing.is_shared:
        return False
    if profile.living_arrangement == "entire_place" and listing.is_shared:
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


class Live4LifeConnector(BaseConnector):
    """Direct REST JSON connector for Live4Life in Madrid."""

    name = "live4life"

    def __init__(
        self,
        cards_url: str = LIVE4LIFE_CARDS_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_items: int = _DEFAULT_MAX_ITEMS,
    ) -> None:
        self.cards_url = cards_url
        self.timeout = timeout
        self.max_pages = max(1, int(max_pages))
        self.max_items = max(1, int(max_items))

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _l4l_headers(settings)

        # Fetch both rooms (FR) and general listings if profiles need both, or targeted if only rooms.
        wants_rooms = not enabled_profiles or any(
            (not p.property_types or "room" in p.property_types)
            and p.living_arrangement != "entire_place"
            for p in enabled_profiles
        )
        wants_entire = not enabled_profiles or any(
            (not p.property_types or any(pt != "room" for pt in p.property_types))
            and p.living_arrangement != "shared"
            for p in enabled_profiles
        )

        queries: list[dict[str, str]] = []
        if wants_rooms:
            queries.append(
                {"zone": "Madrid", "exclude": "IN", "media": "true", "type_property": "FR"}
            )
        if wants_entire:
            queries.append({"zone": "Madrid", "exclude": "IN", "media": "true"})

        by_id: dict[str, RawListing] = {}
        try:
            with httpx.Client(
                timeout=self.timeout, follow_redirects=True, headers=headers
            ) as client:
                pages_per_query = max(1, self.max_pages // max(1, len(queries)))
                for base_params in queries:
                    for page in range(1, pages_per_query + 1):
                        params = {**base_params, "page": str(page)}
                        resp = client.get(self.cards_url, params=params)
                        if not resp.is_success:
                            logger.warning(
                                "Live4LifeConnector returned HTTP %d on page %d.",
                                resp.status_code,
                                page,
                            )
                            break

                        page_items, has_next, _ = parse_live4life_response(resp.json())
                        if not page_items:
                            break
                        for item in page_items:
                            by_id.setdefault(item.external_id, item)
                        if not has_next:
                            break
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Live4LifeConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in Live4LifeConnector: %s", exc)
            return []

        all_items = list(by_id.values())
        if enabled_profiles:
            filtered = [
                item
                for item in all_items
                if any(_matches_profile(item, prof) for prof in enabled_profiles)
            ]
        else:
            filtered = all_items

        results = filtered[: self.max_items]
        logger.info(
            "Live4LifeConnector fetched %d/%d listings (from %d raw).",
            len(results),
            len(filtered),
            len(all_items),
        )
        return results

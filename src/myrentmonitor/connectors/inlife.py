"""Direct JSON search API connector for Inlife Housing rooms and studios in Madrid."""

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

INLIFE_BASE_URL = "https://www.inlifehousing.com"
INLIFE_SEARCH_API_URL = "https://www.inlifehousing.com/api/map/query"
INLIFE_IMAGE_PREFIX = "https://inlife-new.s3.eu-west-1.amazonaws.com/houses/"

_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_PAGES = 6
_DEFAULT_MAX_ITEMS = 250

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _inlife_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{INLIFE_BASE_URL}/en/madrid/rent",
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


def _build_inlife_image_urls(hit: dict[str, Any]) -> list[str]:
    house_id = str(hit.get("id") or "").strip()
    room_obj = hit.get("room") if isinstance(hit.get("room"), dict) else {}
    raw_photos: list[str] = []

    for bucket in (
        room_obj.get("photos"),
        hit.get("room_photos"),
        hit.get("photos"),
    ):
        if not isinstance(bucket, list):
            continue
        for entry in bucket:
            if not isinstance(entry, str) or not entry.strip():
                continue
            fname = entry.strip()
            if fname.lower().startswith(("http://", "https://")):
                raw_photos.append(fname)
            elif house_id:
                raw_photos.append(f"{INLIFE_IMAGE_PREFIX}{house_id}{fname}")

    return normalize_image_urls(raw_photos, base_url=INLIFE_BASE_URL, limit=8)


def parse_inlife_hit(hit: dict[str, Any]) -> RawListing | None:
    """Parse one Inlife `/api/map/query` hit dict into a normalized `RawListing`."""
    if not isinstance(hit, dict):
        return None

    region = str(hit.get("region") or "").strip()
    if region and "madrid" not in strip_accents(region):
        return None

    room_obj = hit.get("room") if isinstance(hit.get("room"), dict) else {}
    raw_id = hit.get("room_id") or room_obj.get("id") or hit.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = (
        _as_finite_float(room_obj.get("rent"))
        or _as_finite_float(room_obj.get("minRent"))
        or _as_finite_float(hit.get("minRent"))
        or _as_finite_float(hit.get("maxRent"))
    )
    if price is None or price <= 0:
        return None

    title_obj = hit.get("title")
    if isinstance(title_obj, dict):
        title = str(
            title_obj.get("es") or title_obj.get("en") or ""
        ).strip()
    else:
        title = str(title_obj or "").strip()

    slugs = room_obj.get("url_slugs") if isinstance(room_obj.get("url_slugs"), dict) else {}
    if not slugs and isinstance(hit.get("url_slugs"), dict):
        slugs = hit["url_slugs"]
    slug = str(slugs.get("es") or slugs.get("en") or "").strip()
    if slug:
        url = f"{INLIFE_BASE_URL}/es/house/{slug.lstrip('/')}"
    else:
        url = f"{INLIFE_BASE_URL}/en/madrid/rent"

    accommodation = str(hit.get("accommodation") or "").strip().lower()
    has_rooms = bool(hit.get("has_rooms")) or accommodation == "rooms" or bool(room_obj)
    bedrooms = _as_int(hit.get("bedrooms"))
    if bedrooms is not None and bedrooms < 0:
        bedrooms = None

    title_norm = strip_accents(title)
    if has_rooms:
        property_type: PropertyTypeLiteral = "room"
        is_shared = True
        rooms = 1
        max_roommates = bedrooms if (bedrooms is not None and 2 <= bedrooms <= 15) else None
    else:
        is_shared = False
        max_roommates = None
        if "estudio" in title_norm or "studio" in title_norm or bedrooms == 0:
            property_type = "studio"
            rooms = 0
        elif bedrooms == 1:
            property_type = "1br"
            rooms = 1
        elif bedrooms == 2:
            property_type = "2br"
            rooms = 2
        else:
            property_type = "other"
            rooms = bedrooms

    neighborhood = str(hit.get("neighborhood") or "").strip()
    if neighborhood.lower() == "other":
        neighborhood = ""
    address = str(hit.get("address") or "").strip()
    location_hint = " ".join(part for part in (neighborhood, address, title) if part)
    zone, municipality = infer_zone_and_municipality(
        location_hint, fallback_zone="Madrid"
    )

    if not title:
        title = (
            f"Habitación en {zone}"
            if is_shared
            else f"Alojamiento en {zone}"
        )

    coords = hit.get("coordinates") if isinstance(hit.get("coordinates"), dict) else {}
    latitude = _as_finite_float(coords.get("lat"))
    longitude = _as_finite_float(coords.get("lon"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    has_elevator = hit.get("elevator") if isinstance(hit.get("elevator"), bool) else None
    has_private_bathroom: bool | None = (
        room_obj.get("privateBathroom")
        if isinstance(room_obj.get("privateBathroom"), bool)
        else (True if not is_shared else None)
    )
    has_terrace: bool | None = (
        room_obj.get("balcony")
        if isinstance(room_obj.get("balcony"), bool)
        else None
    )
    available_from = _parse_iso_date(
        room_obj.get("firstAvailability") or hit.get("firstAvailability")
    )

    desc_parts: list[str] = []
    if bedrooms is not None and is_shared:
        desc_parts.append(f"Piso compartido de {bedrooms} habitaciones.")
    if hit.get("billsIncluded") is True:
        desc_parts.append("Gastos incluidos.")
    extras: list[str] = []
    if hit.get("wifi") is True:
        extras.append("wifi")
    if room_obj.get("ac") is True:
        extras.append("aire acondicionado")
    if has_private_bathroom is True:
        extras.append("baño privado")
    if has_terrace is True:
        extras.append("balcón")
    if has_elevator is True:
        extras.append("ascensor")
    if str(hit.get("cleaningLady") or "").lower() == "yes":
        extras.append("limpieza incluida")
    if extras:
        desc_parts.append("Equipamiento: " + ", ".join(extras) + ".")

    metro_lines = hit.get("metro_lines")
    if isinstance(metro_lines, list) and metro_lines:
        lines_str = ", ".join(str(m) for m in metro_lines if str(m).strip())
        if lines_str:
            desc_parts.append(f"Líneas de metro: {lines_str}.")

    unis = hit.get("universities")
    if isinstance(unis, list) and unis:
        unis_str = ", ".join(str(u) for u in unis[:3] if str(u).strip())
        if unis_str:
            desc_parts.append(f"Universidades cercanas: {unis_str}.")

    description = " ".join(desc_parts).strip()
    attrs = extract_rental_attributes(title, description, property_type)
    if has_private_bathroom is None and attrs["has_private_bathroom"] is not None:
        has_private_bathroom = bool(attrs["has_private_bathroom"])
    if has_terrace is None and attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])

    return RawListing(
        external_id=external_id,
        source="inlife",
        url=url,
        title=title[:500],
        description=description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=address[:500] if address else None,
        latitude=latitude,
        longitude=longitude,
        price=round(price, 2),
        rooms=rooms,
        has_elevator=has_elevator,
        is_furnished=True,
        image_urls=_build_inlife_image_urls(hit),
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=has_private_bathroom,
        has_terrace=has_terrace,
        available_from=available_from,
    )


def parse_inlife_response(payload: Any) -> tuple[list[RawListing], int]:
    """Parse `/api/map/query` JSON payload into `(listings, total)`."""
    if not isinstance(payload, dict):
        return [], 0

    raw_total = payload.get("total")
    total = int(raw_total) if isinstance(raw_total, int) and raw_total >= 0 else 0

    hits = payload.get("hits")
    if not isinstance(hits, list):
        return [], total

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for hit in hits:
        item = parse_inlife_hit(hit)
        if item is None or item.external_id in seen_ids:
            continue
        seen_ids.add(item.external_id)
        listings.append(item)

    return listings, total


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


class InlifeConnector(BaseConnector):
    """Direct JSON search API connector for Inlife Housing in Madrid."""

    name = "inlife"

    def __init__(
        self,
        search_url: str = INLIFE_SEARCH_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_items: int = _DEFAULT_MAX_ITEMS,
    ) -> None:
        self.search_url = search_url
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
        headers = _inlife_headers(settings)

        max_budget = 2500
        if enabled_profiles:
            priced = [p.max_price for p in enabled_profiles if p.max_price is not None]
            if priced:
                max_budget = max(500, int(max(priced)))

        try:
            with httpx.Client(
                timeout=self.timeout, follow_redirects=True, headers=headers
            ) as client:
                by_id: dict[str, RawListing] = {}
                for page in range(self.max_pages):
                    params = {
                        "city": "Madrid",
                        "budgetMax": str(max_budget),
                        "numTenants": "1",
                        "sort": "recommended",
                        "type": "all",
                        "bounds": "MOBILE",
                        "page": str(page),
                    }
                    resp = client.get(self.search_url, params=params)
                    if not resp.is_success:
                        logger.warning(
                            "InlifeConnector search returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    page_items, total = parse_inlife_response(resp.json())
                    if not page_items:
                        break
                    for item in page_items:
                        by_id.setdefault(item.external_id, item)
                    if total > 0 and len(by_id) >= total:
                        break
                    if len(by_id) >= self.max_items * 2:
                        break
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("InlifeConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in InlifeConnector: %s", exc)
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
            "InlifeConnector fetched %d/%d listings (from %d raw).",
            len(results),
            len(filtered),
            len(all_items),
        )
        return results

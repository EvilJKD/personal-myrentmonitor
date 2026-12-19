"""Direct JSON API connector for Muppy coliving rooms in Madrid."""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    infer_zone_and_municipality,
    normalize_image_urls,
    strip_accents,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

MUPPY_BASE_URL = "https://muppy.com"
MUPPY_API_URL = "https://muppy-proxy.muppy.workers.dev"

_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_PAGES = 15
_DEFAULT_MAX_ITEMS = 250

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _muppy_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Origin": MUPPY_BASE_URL,
        "Referer": f"{MUPPY_BASE_URL}/es/coliving/madrid",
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


def _extract_muppy_images(room: dict[str, Any]) -> list[str]:
    raw_images = room.get("images")
    if not isinstance(raw_images, list):
        return []
    ordered = sorted(
        (img for img in raw_images if isinstance(img, dict) and img.get("url")),
        key=lambda img: _as_int(img.get("order")) or 999,
    )
    return normalize_image_urls(
        [str(img["url"]) for img in ordered],
        base_url=MUPPY_BASE_URL,
        limit=8,
    )


def parse_muppy_response(payload: Any) -> tuple[list[RawListing], bool, int]:
    """Parse `muppy-proxy.muppy.workers.dev` JSON into `(listings, has_next, total_count)`."""
    if not isinstance(payload, dict):
        return [], False, 0

    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    total_count = _as_int(meta.get("total_count")) or 0
    has_next = bool(meta.get("has_next_page"))

    raw_homes = payload.get("homes")
    homes_by_id: dict[int, dict[str, Any]] = {}
    if isinstance(raw_homes, list):
        for home in raw_homes:
            if not isinstance(home, dict):
                continue
            hid = _as_int(home.get("id"))
            if hid is not None:
                homes_by_id[hid] = home

    raw_rooms = payload.get("rooms")
    if not isinstance(raw_rooms, list):
        return [], has_next, total_count

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for room in raw_rooms:
        if not isinstance(room, dict):
            continue
        room_id = _as_int(room.get("id"))
        if room_id is None:
            continue
        external_id = str(room_id)
        if external_id in seen_ids:
            continue

        home_id = _as_int(room.get("home_id"))
        home = homes_by_id.get(home_id) if home_id is not None else None
        if home is not None:
            city = str(home.get("city") or "").strip()
            if city and "madrid" not in strip_accents(city):
                continue

        price = _as_finite_float(room.get("min_monthly_price")) or _as_finite_float(
            room.get("price")
        )
        if price is None or price <= 0:
            continue

        size_sqm = _as_finite_float(room.get("size"))
        if size_sqm is not None and size_sqm <= 0:
            size_sqm = None

        district = str((home or {}).get("district") or "").strip()
        reduced_address = str((home or {}).get("reduced_address") or "").strip()
        alias = str((home or {}).get("alias") or "").strip()
        address = reduced_address or alias or None

        zone, municipality = infer_zone_and_municipality(
            f"{district} {address or ''}", fallback_zone="Madrid"
        )

        latitude = _as_finite_float((home or {}).get("latitude"))
        longitude = _as_finite_float((home or {}).get("longitude"))
        if latitude is not None and not (-90.0 <= latitude <= 90.0):
            latitude = None
        if longitude is not None and not (-180.0 <= longitude <= 180.0):
            longitude = None

        bedrooms = _as_int((home or {}).get("bedrooms"))
        bathrooms = _as_int((home or {}).get("bathrooms"))
        home_sqm = _as_finite_float((home or {}).get("square_meters"))
        max_roommates = (
            bedrooms if (bedrooms is not None and 2 <= bedrooms <= 15) else None
        )

        has_private_bathroom = (
            room.get("bathroom") if isinstance(room.get("bathroom"), bool) else None
        )
        has_terrace = (
            room.get("balcony") if isinstance(room.get("balcony"), bool) else None
        )
        available_from = _parse_iso_date(room.get("available_from"))

        home_ref = _as_int(room.get("home_ref"))
        ref_prefix = f"Habitación {home_ref}" if home_ref is not None else "Habitación"
        place_label = address or district or zone
        title = f"{ref_prefix} — {place_label}"

        if home_id is not None:
            url = f"{MUPPY_BASE_URL}/es/coliving/booking?house_id={home_id}&room_id={room_id}"
        else:
            url = f"{MUPPY_BASE_URL}/es/coliving/madrid"

        desc_parts: list[str] = [f"Coliving Muppy en {district or zone}."]
        if bedrooms is not None:
            sqm_str = f" · {int(home_sqm)} m²" if home_sqm else ""
            bath_str = f" · {bathrooms} baños" if bathrooms else ""
            desc_parts.append(f"Piso de {bedrooms} hab.{bath_str}{sqm_str}.")
        tags: list[str] = []
        if room.get("exterior") is True:
            tags.append("exterior")
        if has_terrace is True:
            tags.append("balcón")
        if has_private_bathroom is True:
            tags.append("baño privado")
        if room.get("couples") is True:
            tags.append("admite parejas")
        if tags:
            desc_parts.append("Características: " + ", ".join(tags) + ".")
        desc_parts.append("Suministros y Wi-Fi incluidos (estancia mínima 3 meses).")

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="muppy",
                url=url,
                title=title[:500],
                description=" ".join(desc_parts).strip()[:2000],
                property_type="room",
                zone=zone,
                municipality=municipality,
                address=address[:500] if address else None,
                latitude=latitude,
                longitude=longitude,
                price=round(price, 2),
                size_sqm=size_sqm,
                rooms=1,
                bathrooms=bathrooms,
                is_furnished=True,
                image_urls=_extract_muppy_images(room),
                is_shared=True,
                max_roommates=max_roommates,
                has_private_bathroom=has_private_bathroom,
                has_terrace=has_terrace,
                available_from=available_from,
            )
        )

    return listings, has_next, total_count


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


class MuppyConnector(BaseConnector):
    """Direct JSON API connector for Muppy coliving rooms in Madrid."""

    name = "muppy"

    def __init__(
        self,
        api_url: str = MUPPY_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        max_items: int = _DEFAULT_MAX_ITEMS,
    ) -> None:
        self.api_url = api_url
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
        headers = _muppy_headers(settings)

        by_id: dict[str, RawListing] = {}
        try:
            with httpx.Client(
                timeout=self.timeout, follow_redirects=True, headers=headers
            ) as client:
                for page in range(1, self.max_pages + 1):
                    resp = client.get(
                        self.api_url,
                        params={"city": "Madrid", "page": str(page)},
                    )
                    if not resp.is_success:
                        logger.warning(
                            "MuppyConnector returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    page_items, has_next, _ = parse_muppy_response(resp.json())
                    if not page_items:
                        break
                    for item in page_items:
                        by_id.setdefault(item.external_id, item)
                    if not has_next:
                        break
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("MuppyConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in MuppyConnector: %s", exc)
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
            "MuppyConnector fetched %d/%d listings (from %d raw).",
            len(results),
            len(filtered),
            len(all_items),
        )
        return results

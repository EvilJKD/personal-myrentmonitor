"""Direct ASP.NET ASMX JSON catalog connector for DFLAT Madrid apartments and rooms."""

from __future__ import annotations

import json
import logging
import math
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    MADRID_SURROUNDING_MUNICIPALITIES,
    BaseConnector,
    extract_rental_attributes,
    infer_zone_and_municipality,
    normalize_image_urls,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

DFLAT_BASE_URL = "https://www.dflatmadrid.com"
DFLAT_CATALOG_API_URL = "https://www.dflatmadrid.com/WebService.asmx/Catalog"
DFLAT_CATALOG_PAYLOAD: dict[str, Any] = {
    "type": "monthly",
    "group": 0,
    "language": "es",
}

_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_ITEMS = 250

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _dflat_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Content-Type": "application/json; charset=UTF-8",
        "Origin": DFLAT_BASE_URL,
        "Referer": f"{DFLAT_BASE_URL}/es/",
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


def _is_madrid_city(city: str) -> bool:
    norm = strip_accents(city or "").strip()
    if not norm:
        return True
    if "madrid" in norm:
        return True
    return norm in MADRID_SURROUNDING_MUNICIPALITIES


def parse_dflat_item(item: dict[str, Any]) -> RawListing | None:
    """Parse one DFLAT `Catalog` entry into a normalized `RawListing`."""
    if not isinstance(item, dict):
        return None

    city = str(item.get("city") or "").strip()
    if not _is_madrid_city(city):
        return None

    raw_id = item.get("lodging_id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = _as_finite_float(item.get("minimum_monthly_rate"))
    if price is None or price <= 0:
        return None

    lodging_type = str(item.get("lodging_type") or "").strip()
    raw_rooms = _as_int(item.get("number_of_rooms"))
    if raw_rooms is not None and raw_rooms < 0:
        raw_rooms = None
    bathrooms = _as_int(item.get("number_of_bathrooms"))
    if bathrooms is not None and bathrooms < 0:
        bathrooms = None

    surface = _as_finite_float(item.get("surface"))
    if surface is not None and surface <= 0:
        surface = None
    terrace_sqm = _as_finite_float(item.get("surface_terrace")) or 0.0

    headline = str(item.get("headline") or item.get("lodging_name") or "").strip()
    raw_desc = str(item.get("description") or "").strip()
    region = str(item.get("region") or "").strip()
    zip_code = str(item.get("zip") or "").strip()

    zone, municipality = infer_zone_and_municipality(
        f"{region} {headline} {city}", fallback_zone="Madrid"
    )

    if lodging_type == "89":
        property_type: PropertyTypeLiteral = "room"
        is_shared = True
        rooms = 1
    else:
        is_shared = False
        rooms = raw_rooms
        headline_norm = strip_accents(headline)
        if "estudio" in headline_norm or "studio" in headline_norm or raw_rooms == 0:
            property_type = "studio"
            rooms = 0
        elif raw_rooms == 1:
            property_type = "1br"
        elif raw_rooms == 2:
            property_type = "2br"
        else:
            property_type = "other"

    latitude = _as_finite_float(item.get("latitude"))
    longitude = _as_finite_float(item.get("longitude"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    equip = (
        item.get("lodging_equipment")
        if isinstance(item.get("lodging_equipment"), dict)
        else {}
    )
    has_elevator = (
        equip.get("elevator") if isinstance(equip.get("elevator"), bool) else None
    )
    has_terrace: bool | None = None
    if equip.get("terrace") is True or equip.get("balcony") is True or terrace_sqm > 0:
        has_terrace = True
    elif equip.get("terrace") is False and equip.get("balcony") is False:
        has_terrace = False

    equip_labels: list[str] = []
    for key, label in (
        ("air_conditioning", "aire acondicionado"),
        ("heating", "calefacción"),
        ("free_wifi", "wifi"),
        ("wifi", "wifi"),
        ("swimming_pool", "piscina"),
        ("parking_lot", "parking"),
        ("washing_machine", "lavadora"),
        ("dishwasher", "lavavajillas"),
    ):
        if equip.get(key) is True and label not in equip_labels:
            equip_labels.append(label)

    desc_parts: list[str] = []
    if raw_desc:
        desc_parts.append(raw_desc)
    desc_parts.append("Alquiler mensual temporal amueblado en Madrid (DFLAT).")
    if equip_labels:
        desc_parts.append("Equipamiento: " + ", ".join(equip_labels) + ".")
    description = " ".join(desc_parts).strip()

    attrs = extract_rental_attributes(headline, description, property_type)
    if has_terrace is None and attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])

    raw_addr = str(item.get("address") or "").strip()
    if raw_addr in ("-", ""):
        address = f"{region or zone} ({zip_code})" if zip_code else (region or zone)
    else:
        address = f"{raw_addr} ({zip_code})" if zip_code and zip_code not in raw_addr else raw_addr

    image_urls = normalize_image_urls(
        [item.get("image_tick")] if isinstance(item.get("image_tick"), str) else [],
        base_url=DFLAT_BASE_URL,
        limit=8,
    )

    return RawListing(
        external_id=external_id,
        source="dflat",
        url=f"{DFLAT_BASE_URL}/es/alquiler-m{external_id}",
        title=(headline or f"Alojamiento en {zone}")[:500],
        description=description[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=address[:500] if address else None,
        latitude=latitude,
        longitude=longitude,
        price=round(price, 2),
        size_sqm=surface,
        rooms=rooms,
        bathrooms=bathrooms,
        has_elevator=has_elevator,
        is_furnished=True,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
        has_private_bathroom=True if not is_shared else attrs["has_private_bathroom"],  # type: ignore[arg-type]
        has_terrace=has_terrace,
    )


def parse_dflat_catalog_response(payload: Any) -> list[RawListing]:
    """Parse ASP.NET `{"d": "{\"Catalog\": [...]}"}` response into `RawListing` objects."""
    if not isinstance(payload, dict):
        return []

    inner = payload.get("d")
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            return []
    if not isinstance(inner, dict):
        return []

    raw_items = inner.get("Catalog")
    if not isinstance(raw_items, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for entry in raw_items:
        item = parse_dflat_item(entry)
        if item is None or item.external_id in seen_ids:
            continue
        seen_ids.add(item.external_id)
        listings.append(item)

    return listings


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


class DflatConnector(BaseConnector):
    """Direct ASP.NET ASMX JSON connector for DFLAT Madrid."""

    name = "dflat"

    def __init__(
        self,
        catalog_url: str = DFLAT_CATALOG_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_items: int = _DEFAULT_MAX_ITEMS,
    ) -> None:
        self.catalog_url = catalog_url
        self.timeout = timeout
        self.max_items = max(1, int(max_items))

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _dflat_headers(settings)

        try:
            with httpx.Client(
                timeout=self.timeout, follow_redirects=True, headers=headers
            ) as client:
                resp = client.post(self.catalog_url, json=DFLAT_CATALOG_PAYLOAD)
                if not resp.is_success:
                    logger.warning(
                        "DflatConnector catalog returned HTTP %d.",
                        resp.status_code,
                    )
                    return []
                all_items = parse_dflat_catalog_response(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("DflatConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in DflatConnector: %s", exc)
            return []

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
            "DflatConnector fetched %d/%d listings (from %d raw).",
            len(results),
            len(filtered),
            len(all_items),
        )
        return results

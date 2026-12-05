"""Apify actor connector for Idealista and Fotocasa datasets."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_image_urls_from_payload,
    extract_rental_attributes,
    infer_zone_and_municipality,
    normalize_property_type,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

APIFY_RUN_SYNC_URL = (
    "https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items"
)


def _to_float(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.replace("€", "").replace("m²", "").replace(".", "").replace(",", ".").strip()
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _to_int(value: Any) -> int | None:
    val = _to_float(value)
    return int(val) if val is not None and val >= 0 else None


def normalize_apify_idealista_item(item: dict[str, Any]) -> RawListing | None:
    """Normalize an Apify Idealista actor output item into a `RawListing`."""
    price = _to_float(item.get("price") or item.get("priceInfo", {}).get("amount"))
    if price is None or price <= 0:
        return None

    external_id = str(
        item.get("propertyCode") or item.get("id") or item.get("adId") or ""
    ).strip()
    url = str(item.get("url") or item.get("detailUrl") or "").strip()
    if not external_id or not url:
        return None

    size_sqm = _to_float(item.get("size") or item.get("surface"))
    if size_sqm is not None and size_sqm <= 0:
        size_sqm = None

    rooms = _to_int(item.get("rooms") or item.get("bedrooms"))
    bathrooms = _to_int(item.get("bathrooms"))

    district = str(item.get("district") or item.get("neighborhood") or "").strip()
    municipality = str(item.get("municipality") or "Madrid").strip() or "Madrid"
    address = str(item.get("address") or "").strip() or None

    zone, inferred_muni = infer_zone_and_municipality(
        f"{district} {municipality} {address or ''}",
        fallback_zone=district or municipality,
    )
    if district:
        zone = district
    if municipality.lower() == "madrid":
        municipality = inferred_muni

    title = str(
        item.get("title")
        or item.get("suggestedTexts", {}).get("title")
        or f"Alquiler en {zone}"
    ).strip()
    description = str(item.get("description") or "").strip()

    raw_type = str(item.get("propertyType") or "")
    prop_type = normalize_property_type(f"{raw_type} {title}", rooms=rooms)

    lat = _to_float(item.get("latitude") or item.get("lat"))
    lon = _to_float(item.get("longitude") or item.get("lng") or item.get("lon"))
    floor_raw = item.get("floor")
    floor = str(floor_raw).strip() if floor_raw is not None and str(floor_raw).strip() else None

    has_elevator = item.get("hasLift")
    if not isinstance(has_elevator, bool):
        has_elevator = None

    image_urls = extract_image_urls_from_payload(item, limit=8)
    attrs = extract_rental_attributes(title, description, prop_type)

    is_shared = (
        item["isShared"]
        if isinstance(item.get("isShared"), bool)
        else (
            item["shared"]
            if isinstance(item.get("shared"), bool)
            else bool(attrs["is_shared"])
        )
    )

    max_roommates = attrs["max_roommates"]
    if is_shared:
        raw_rm = _to_int(item.get("maxRoommates") or item.get("roommates"))
        if raw_rm is not None and raw_rm > 0:
            max_roommates = raw_rm
    else:
        max_roommates = None

    has_private_bathroom = attrs["has_private_bathroom"]
    for key in ("hasPrivateBathroom", "privateBathroom"):
        if isinstance(item.get(key), bool):
            has_private_bathroom = item[key]
            break

    has_terrace = attrs["has_terrace"]
    for key in ("hasTerrace", "terrace", "hasBalcony", "balcony"):
        if isinstance(item.get(key), bool):
            has_terrace = item[key]
            break

    return RawListing(
        external_id=external_id,
        source="apify_idealista",
        url=url,
        title=title[:500],
        description=description[:2000],
        property_type=prop_type,
        zone=zone,
        municipality=municipality,
        address=address,
        latitude=lat,
        longitude=lon,
        price=price,
        size_sqm=size_sqm,
        rooms=rooms,
        bathrooms=bathrooms,
        floor=floor,
        has_elevator=has_elevator,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=max_roommates,  # type: ignore[arg-type]
        has_private_bathroom=has_private_bathroom,  # type: ignore[arg-type]
        has_terrace=has_terrace,  # type: ignore[arg-type]
    )


def normalize_apify_fotocasa_item(item: dict[str, Any]) -> RawListing | None:
    """Normalize an Apify Fotocasa actor output item into a `RawListing`."""
    price = _to_float(item.get("price") or item.get("priceAmount"))
    if price is None or price <= 0:
        return None

    external_id = str(item.get("id") or item.get("propertyId") or "").strip()
    url = str(item.get("url") or item.get("detailUrl") or "").strip()
    if not external_id or not url:
        return None

    size_sqm = _to_float(item.get("surface") or item.get("size") or item.get("sqm"))
    if size_sqm is not None and size_sqm <= 0:
        size_sqm = None

    rooms = _to_int(item.get("rooms") or item.get("bedrooms"))
    bathrooms = _to_int(item.get("bathrooms"))

    raw_loc = str(
        item.get("district")
        or item.get("neighborhood")
        or item.get("location")
        or item.get("municipality")
        or "Madrid"
    ).strip()
    zone, municipality = infer_zone_and_municipality(raw_loc, fallback_zone=raw_loc)

    title = str(item.get("title") or f"Alquiler en {zone}").strip()
    description = str(item.get("description") or "").strip()
    raw_type = str(item.get("subtype") or item.get("propertyType") or "")
    prop_type = normalize_property_type(f"{raw_type} {title}", rooms=rooms)

    coords = item.get("coordinates") if isinstance(item.get("coordinates"), dict) else {}
    lat = _to_float(item.get("latitude") or coords.get("latitude") or coords.get("lat"))
    lon = _to_float(item.get("longitude") or coords.get("longitude") or coords.get("lng"))

    address = str(item.get("address") or "").strip() or None
    floor_raw = item.get("floor")
    floor = str(floor_raw).strip() if floor_raw is not None and str(floor_raw).strip() else None

    has_elevator = item.get("hasElevator")
    if not isinstance(has_elevator, bool):
        has_elevator = None

    image_urls = extract_image_urls_from_payload(item, limit=8)
    attrs = extract_rental_attributes(title, description, prop_type)

    is_shared = (
        item["isShared"]
        if isinstance(item.get("isShared"), bool)
        else (
            item["shared"]
            if isinstance(item.get("shared"), bool)
            else bool(attrs["is_shared"])
        )
    )

    max_roommates = attrs["max_roommates"]
    if is_shared:
        raw_rm = _to_int(item.get("maxRoommates") or item.get("roommates"))
        if raw_rm is not None and raw_rm > 0:
            max_roommates = raw_rm
    else:
        max_roommates = None

    has_private_bathroom = attrs["has_private_bathroom"]
    for key in ("hasPrivateBathroom", "privateBathroom"):
        if isinstance(item.get(key), bool):
            has_private_bathroom = item[key]
            break

    has_terrace = attrs["has_terrace"]
    for key in ("hasTerrace", "terrace", "hasBalcony", "balcony"):
        if isinstance(item.get(key), bool):
            has_terrace = item[key]
            break

    return RawListing(
        external_id=external_id,
        source="apify_fotocasa",
        url=url,
        title=title[:500],
        description=description[:2000],
        property_type=prop_type,
        zone=zone,
        municipality=municipality,
        address=address,
        latitude=lat,
        longitude=lon,
        price=price,
        size_sqm=size_sqm,
        rooms=rooms,
        bathrooms=bathrooms,
        floor=floor,
        has_elevator=has_elevator,
        image_urls=image_urls,
        is_shared=is_shared,
        max_roommates=max_roommates,  # type: ignore[arg-type]
        has_private_bathroom=has_private_bathroom,  # type: ignore[arg-type]
        has_terrace=has_terrace,  # type: ignore[arg-type]
    )


class ApifyConnector(BaseConnector):
    """Fetches Idealista and/or Fotocasa listings via Apify Actors."""

    name = "apify"

    def __init__(self, timeout: float = 120.0, max_items: int = 100) -> None:
        self.timeout = timeout
        self.max_items = max_items

    def is_configured(self, settings: Settings) -> bool:
        return bool(
            settings.apify_token
            and (settings.apify_idealista_actor or settings.apify_fotocasa_actor)
        )

    def _build_actor_input(self, searches: list[SearchProfile]) -> dict[str, Any]:
        enabled = [s for s in searches if s.enabled]
        zones = sorted({z for s in enabled for z in s.zones})
        max_prices = [s.max_price for s in enabled if s.max_price is not None]
        payload: dict[str, Any] = {
            "operation": "rent",
            "location": "Madrid",
            "zones": zones,
            "maxItems": self.max_items,
        }
        if max_prices:
            payload["maxPrice"] = int(max(max_prices))
        return payload

    def _run_actor(
        self,
        client: httpx.Client,
        actor_id: str,
        token: str,
        actor_input: dict[str, Any],
        user_agent: str,
    ) -> list[dict[str, Any]]:
        url = APIFY_RUN_SYNC_URL.format(actor_id=actor_id)
        response = client.post(
            url,
            params={"token": token},
            json=actor_input,
            headers={"User-Agent": user_agent},
        )
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, list) else []

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not self.is_configured(settings):
            logger.debug("ApifyConnector not configured; skipping.")
            return []

        token = settings.apify_token or ""
        actor_input = self._build_actor_input(searches)
        results: list[RawListing] = []
        seen_keys: set[tuple[str, str]] = set()

        with httpx.Client(timeout=self.timeout) as client:
            if settings.apify_idealista_actor:
                try:
                    items = self._run_actor(
                        client,
                        settings.apify_idealista_actor,
                        token,
                        actor_input,
                        settings.user_agent,
                    )
                    for item in items:
                        listing = normalize_apify_idealista_item(item)
                        if listing:
                            key = (listing.source, listing.external_id)
                            if key not in seen_keys:
                                seen_keys.add(key)
                                results.append(listing)
                except httpx.HTTPError as exc:
                    logger.warning("Apify Idealista actor failed: %s", exc)

            if settings.apify_fotocasa_actor:
                try:
                    items = self._run_actor(
                        client,
                        settings.apify_fotocasa_actor,
                        token,
                        actor_input,
                        settings.user_agent,
                    )
                    for item in items:
                        listing = normalize_apify_fotocasa_item(item)
                        if listing:
                            key = (listing.source, listing.external_id)
                            if key not in seen_keys:
                                seen_keys.add(key)
                                results.append(listing)
                except httpx.HTTPError as exc:
                    logger.warning("Apify Fotocasa actor failed: %s", exc)

        logger.info("ApifyConnector fetched %d listings.", len(results))
        return results

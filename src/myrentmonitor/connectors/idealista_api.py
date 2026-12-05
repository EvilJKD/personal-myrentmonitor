"""Idealista official REST API connector (OAuth2 client credentials)."""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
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

TOKEN_URL = "https://api.idealista.com/oauth/token"
SEARCH_URL = "https://api.idealista.com/3.5/es/search"
MADRID_CENTER = "40.4168,-3.7038"
DEFAULT_DISTANCE_M = 20000
DEFAULT_MONTHLY_CAP = 95


def parse_idealista_api_item(item: dict[str, Any]) -> RawListing | None:
    """Convert a single Idealista API `elementList` entry into a `RawListing`."""
    try:
        price = float(item["price"])
    except (KeyError, TypeError, ValueError):
        return None
    if price <= 0:
        return None

    external_id = str(item.get("propertyCode") or item.get("id") or "").strip()
    url = str(item.get("url") or "").strip()
    if not external_id or not url:
        return None

    raw_type = str(item.get("propertyType") or "")
    rooms_raw = item.get("rooms")
    rooms = int(rooms_raw) if isinstance(rooms_raw, (int, float)) else None
    bathrooms_raw = item.get("bathrooms")
    bathrooms = int(bathrooms_raw) if isinstance(bathrooms_raw, (int, float)) else None

    size_raw = item.get("size")
    size_sqm: float | None = None
    if isinstance(size_raw, (int, float)) and float(size_raw) > 0:
        size_sqm = float(size_raw)

    district = str(item.get("district") or "").strip()
    neighborhood = str(item.get("neighborhood") or "").strip()
    municipality = str(item.get("municipality") or "Madrid").strip() or "Madrid"
    address = str(item.get("address") or "").strip() or None

    location_hint = " ".join(part for part in (district, neighborhood, municipality) if part)
    inferred_zone, inferred_muni = infer_zone_and_municipality(
        location_hint,
        fallback_zone=district or neighborhood or municipality,
    )
    zone = district or inferred_zone
    if municipality.lower() == "madrid":
        municipality = inferred_muni

    title_parts = [
        str(item.get("suggestedTexts", {}).get("title") or "").strip(),
        f"{raw_type.capitalize()} en {address or zone}" if raw_type else f"Alquiler en {zone}",
    ]
    title = next((p for p in title_parts if p), f"Alquiler en {zone}")
    description = str(item.get("description") or "").strip()

    type_hint = f"{raw_type} {title}"
    if raw_type.lower() == "bedroom":
        prop_type = "room"
    elif raw_type.lower() == "studio":
        prop_type = "studio"
    else:
        prop_type = normalize_property_type(type_hint, rooms=rooms)

    lat_raw = item.get("latitude")
    lon_raw = item.get("longitude")
    latitude = float(lat_raw) if isinstance(lat_raw, (int, float)) else None
    longitude = float(lon_raw) if isinstance(lon_raw, (int, float)) else None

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
        else bool(attrs["is_shared"])
    )

    max_roommates = attrs["max_roommates"]
    if is_shared:
        raw_rm = item.get("maxRoommates") if item.get("maxRoommates") is not None else item.get("roommates")
        if isinstance(raw_rm, int) and not isinstance(raw_rm, bool) and raw_rm > 0:
            max_roommates = raw_rm
    else:
        max_roommates = None

    has_private_bathroom = (
        item["hasPrivateBathroom"]
        if isinstance(item.get("hasPrivateBathroom"), bool)
        else attrs["has_private_bathroom"]
    )

    features_obj = item.get("features") if isinstance(item.get("features"), dict) else {}
    has_terrace: bool | None = None
    for candidate in (
        item.get("hasTerrace"),
        item.get("terrace"),
        item.get("hasBalcony"),
        features_obj.get("hasTerrace"),
        features_obj.get("hasBalcony"),
    ):
        if isinstance(candidate, bool):
            has_terrace = candidate
            break
    if has_terrace is None:
        has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

    return RawListing(
        external_id=external_id,
        source="idealista_api",
        url=url,
        title=title,
        description=description,
        property_type=prop_type,
        zone=zone,
        municipality=municipality,
        address=address,
        latitude=latitude,
        longitude=longitude,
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
        has_terrace=has_terrace,
    )


class IdealistaApiConnector(BaseConnector):
    """Fetches Madrid rental listings via the official Idealista API."""

    name = "idealista_api"

    def __init__(
        self,
        monthly_cap: int = DEFAULT_MONTHLY_CAP,
        quota_file: Path | str = "data/idealista_quota.json",
        center: str = MADRID_CENTER,
        distance_m: int = DEFAULT_DISTANCE_M,
        timeout: float = 20.0,
    ) -> None:
        self.monthly_cap = max(0, monthly_cap)
        self.quota_file = Path(quota_file)
        self.center = center
        self.distance_m = distance_m
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return bool(settings.idealista_api_key and settings.idealista_api_secret)

    @staticmethod
    def _current_month() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def _read_monthly_usage(self) -> int:
        if not self.quota_file.exists():
            return 0
        try:
            data = json.loads(self.quota_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if data.get("month") != self._current_month():
            return 0
        count = data.get("count", 0)
        return int(count) if isinstance(count, int) and count >= 0 else 0

    def _increment_monthly_usage(self) -> int:
        count = self._read_monthly_usage() + 1
        try:
            self.quota_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {"month": self._current_month(), "count": count}
            self.quota_file.write_text(json.dumps(payload), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not persist Idealista API quota state: %s", exc)
        return count

    def remaining_quota(self) -> int:
        """Return remaining API calls allowed for the current calendar month."""
        return max(0, self.monthly_cap - self._read_monthly_usage())

    def _get_access_token(
        self, client: httpx.Client, settings: Settings
    ) -> str | None:
        credentials = f"{settings.idealista_api_key}:{settings.idealista_api_secret}"
        encoded = base64.b64encode(credentials.encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {encoded}",
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "User-Agent": settings.user_agent,
        }
        response = client.post(
            TOKEN_URL,
            headers=headers,
            data={"grant_type": "client_credentials", "scope": "read"},
        )
        response.raise_for_status()
        payload = response.json()
        token = payload.get("access_token")
        return str(token) if token else None

    def _build_queries(self, searches: list[SearchProfile]) -> list[dict[str, Any]]:
        enabled = [s for s in searches if s.enabled]
        if not enabled:
            return []

        wants_rooms = any(
            not s.property_types or "room" in s.property_types for s in enabled
        )
        wants_homes = any(
            not s.property_types
            or any(pt != "room" for pt in s.property_types)
            for s in enabled
        )

        max_prices = [s.max_price for s in enabled if s.max_price is not None]
        overall_max_price = int(max(max_prices)) if max_prices else None

        queries: list[dict[str, Any]] = []
        if wants_homes:
            q: dict[str, Any] = {
                "country": "es",
                "operation": "rent",
                "propertyType": "homes",
                "center": self.center,
                "distance": str(self.distance_m),
                "maxItems": "50",
                "numPage": "1",
                "order": "publicationDate",
                "sort": "desc",
            }
            if overall_max_price is not None:
                q["maxPrice"] = str(overall_max_price)
            queries.append(q)

        if wants_rooms:
            q_room: dict[str, Any] = {
                "country": "es",
                "operation": "rent",
                "propertyType": "bedrooms",
                "center": self.center,
                "distance": str(self.distance_m),
                "maxItems": "50",
                "numPage": "1",
                "order": "publicationDate",
                "sort": "desc",
            }
            if overall_max_price is not None:
                q_room["maxPrice"] = str(overall_max_price)
            queries.append(q_room)

        return queries

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not self.is_configured(settings):
            logger.debug("IdealistaApiConnector not configured; skipping.")
            return []

        if self.remaining_quota() <= 0:
            logger.warning(
                "Idealista API monthly cap (%d) reached; skipping fetch.",
                self.monthly_cap,
            )
            return []

        queries = self._build_queries(searches)
        if not queries:
            return []

        results: list[RawListing] = []
        seen_ids: set[str] = set()

        try:
            with httpx.Client(timeout=self.timeout) as client:
                token = self._get_access_token(client, settings)
                if not token:
                    logger.warning("Idealista API returned no access token.")
                    return []

                headers = {
                    "Authorization": f"Bearer {token}",
                    "User-Agent": settings.user_agent,
                }

                for params in queries:
                    if self.remaining_quota() <= 0:
                        logger.warning(
                            "Idealista API monthly cap (%d) reached mid-run.",
                            self.monthly_cap,
                        )
                        break

                    response = client.post(SEARCH_URL, headers=headers, data=params)
                    self._increment_monthly_usage()
                    response.raise_for_status()
                    payload = response.json()

                    for item in payload.get("elementList", []):
                        listing = parse_idealista_api_item(item)
                        if listing and listing.external_id not in seen_ids:
                            seen_ids.add(listing.external_id)
                            results.append(listing)
        except httpx.HTTPError as exc:
            logger.warning("Idealista API request failed: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in IdealistaApiConnector: %s", exc)

        logger.info("IdealistaApiConnector fetched %d listings.", len(results))
        return results

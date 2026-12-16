"""Polite direct HTTP connector for Badi room-rental listings."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Tag

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_image_urls_from_html_element,
    extract_image_urls_from_payload,
    extract_price,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    strip_accents,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

_BADI_BASE_URL = "https://badi.com"
_BADI_API_URL = "https://api.badiapp.com/v1/search/rooms"
_BADI_HTML_URL = "https://badi.com/es/s/Madrid--Espa%C3%B1a"
_DEFAULT_TIMEOUT = 15.0

_MADRID_SEARCH_PARAMS: dict[str, Any] = {
    "lat": 40.4168,
    "lng": -3.7038,
    "radius": 15000,
    "currency": "EUR",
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

_ELEVATOR_NEGATIVE = (
    r"\bsin\s+ascensor\b",
    r"\bno\s+elevator\b",
    r"\bno\s+lift\b",
)
_ELEVATOR_POSITIVE = (
    r"\bcon\s+ascensor\b",
    r"\bascensor\b",
    r"\belevator\b",
    r"\blift\b",
)
_FURNISHED_NEGATIVE = (
    r"\bsin\s+amueblar\b",
    r"\bno\s+amueblad[oa]\b",
    r"\bunfurnished\b",
)
_FURNISHED_POSITIVE = (
    r"\bamueblad[oa]\b",
    r"\bfurnished\b",
)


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


def _hash_url(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _extract_id_from_url(url: str) -> str:
    match = re.search(r"/(?:rooms|habitaciones)/([^/?#]+)", url)
    if match:
        segment = match.group(1).strip()
        if segment:
            num_match = re.search(r"(\d{4,})$", segment)
            return num_match.group(1) if num_match else segment
    return _hash_url(url)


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


def _as_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "si", "sí", "1", "private"):
            return True
        if lowered in ("false", "no", "0", "shared"):
            return False
    return None


def _first_non_empty_str(mapping: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            nested = val.get("name") or val.get("label") or val.get("title")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return ""


def _extract_price_value(raw: Any) -> float | None:
    if isinstance(raw, dict):
        for key in ("monthly", "amount", "value", "price", "rent"):
            if key in raw:
                parsed = _extract_price_value(raw[key])
                if parsed is not None:
                    return parsed
        return None

    num = _as_finite_float(raw)
    if num is not None:
        return num if num > 0 else None

    if isinstance(raw, str):
        return extract_price(raw)
    return None


def _extract_badi_price(item: dict[str, Any]) -> float | None:
    for key in ("price", "monthly_price", "rent"):
        if key in item:
            val = _extract_price_value(item.get(key))
            if val is not None and val > 0:
                return val

    prices = item.get("prices")
    if isinstance(prices, dict):
        val = _extract_price_value(prices)
        if val is not None and val > 0:
            return val
    return None


def _extract_badi_size(item: dict[str, Any]) -> float | None:
    for key in ("size_sqm", "size", "sqm", "surface", "room_size"):
        raw = item.get(key)
        num = _as_finite_float(raw)
        if num is not None and num > 0:
            return num
        if isinstance(raw, str):
            sqm = extract_sqm(raw)
            if sqm is not None and sqm > 0:
                return sqm
    return None


def _extract_coords_from_obj(obj: Any) -> tuple[float | None, float | None]:
    if isinstance(obj, dict):
        lat = _as_finite_float(obj.get("latitude") if "latitude" in obj else obj.get("lat"))
        lon = _as_finite_float(
            obj.get("longitude")
            if "longitude" in obj
            else obj.get("lng")
            if "lng" in obj
            else obj.get("lon")
        )
        if lat is not None and lon is not None:
            return lat, lon
        if "coordinates" in obj:
            return _extract_coords_from_obj(obj["coordinates"])
    elif isinstance(obj, (list, tuple)) and len(obj) >= 2:
        first = _as_finite_float(obj[0])
        second = _as_finite_float(obj[1])
        if first is not None and second is not None:
            # GeoJSON uses [lng, lat]; swap if first looks like longitude near Spain
            if -20.0 <= first <= 20.0 and 25.0 <= second <= 60.0:
                return second, first
            return first, second
    return None, None


def _extract_badi_coordinates(item: dict[str, Any]) -> tuple[float | None, float | None]:
    lat, lon = _extract_coords_from_obj(item)
    if lat is not None and lon is not None:
        return lat, lon

    for key in ("location", "coordinates", "address", "geo"):
        nested = item.get(key)
        if nested is not None:
            lat, lon = _extract_coords_from_obj(nested)
            if lat is not None and lon is not None:
                return lat, lon
    return None, None


def _collect_amenity_tokens(item: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for field in ("amenities", "features", "services", "characteristics"):
        val = item.get(field)
        if isinstance(val, list):
            for entry in val:
                if isinstance(entry, str):
                    tokens.add(strip_accents(entry).strip())
                elif isinstance(entry, dict):
                    name = entry.get("name") or entry.get("key") or entry.get("slug")
                    enabled = entry.get("value", entry.get("enabled", True))
                    if isinstance(name, str) and enabled:
                        tokens.add(strip_accents(name).strip())
        elif isinstance(val, dict):
            for key, enabled in val.items():
                if _as_optional_bool(enabled) is True:
                    tokens.add(strip_accents(str(key)).strip())
    return tokens


def _extract_bool_from_text(
    text: str,
    positive_patterns: tuple[str, ...],
    negative_patterns: tuple[str, ...],
) -> bool | None:
    cleaned = re.sub(r"\s+", " ", strip_accents(text or "")).strip()
    if any(re.search(pat, cleaned) for pat in negative_patterns):
        return False
    if any(re.search(pat, cleaned) for pat in positive_patterns):
        return True
    return None


def _extract_room_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [entry for entry in payload if isinstance(entry, dict)]

    if not isinstance(payload, dict):
        return []

    for key in ("rooms", "results", "data", "items"):
        val = payload.get(key)
        if isinstance(val, list):
            return [entry for entry in val if isinstance(entry, dict)]
        if isinstance(val, dict):
            nested = _extract_room_items(val)
            if nested:
                return nested

    props = payload.get("props")
    if isinstance(props, dict):
        page_props = props.get("pageProps")
        if isinstance(page_props, dict):
            if "rooms" in page_props:
                nested = _extract_room_items(page_props["rooms"])
                if nested:
                    return nested
            initial_state = page_props.get("initialState")
            if isinstance(initial_state, dict) and "rooms" in initial_state:
                nested = _extract_room_items(initial_state["rooms"])
                if nested:
                    return nested

    return []


def _extract_badi_images(item: dict[str, Any]) -> list[str]:
    enriched = dict(item)
    if "images" not in enriched:
        for alt in ("pictures", "photos", "cover_photo", "cover", "main_image", "photo"):
            if alt in item and item[alt] is not None:
                enriched["images"] = item[alt]
                break
    return extract_image_urls_from_payload(enriched, base_url=_BADI_BASE_URL, limit=8)


def _normalize_badi_url(raw_url: str | None, external_id: str) -> str:
    if raw_url and raw_url.strip():
        cleaned = raw_url.strip()
        if cleaned.lower().startswith(("http://", "https://")):
            return cleaned
        return urljoin(_BADI_BASE_URL, cleaned)
    return f"{_BADI_BASE_URL}/es/rooms/{external_id}"


def parse_badi_json(
    payload: Any, default_zone: str = "Madrid"
) -> list[RawListing]:
    """Parse a Badi JSON payload (API response, Next.js props, or room list) into `RawListing` objects."""
    items = _extract_room_items(payload)
    if not items:
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for item in items:
        price = _extract_badi_price(item)
        if price is None or price <= 0:
            continue

        raw_url_val = _first_non_empty_str(
            item, ("url", "link", "permalink", "canonical_url")
        )
        raw_id = ""
        for id_key in ("id", "room_id", "slug"):
            val = item.get(id_key)
            if val is not None and not isinstance(val, (bool, dict, list)):
                candidate = str(val).strip()
                if candidate:
                    raw_id = candidate
                    break

        if not raw_id and not raw_url_val:
            continue

        normalized_url_preview = (
            _normalize_badi_url(raw_url_val, raw_id or "room") if raw_url_val else ""
        )
        external_id = raw_id or _hash_url(normalized_url_preview)
        if external_id in seen_ids:
            continue

        url = _normalize_badi_url(raw_url_val, external_id)

        location_dict = item.get("location") if isinstance(item.get("location"), dict) else {}
        address_dict = item.get("address") if isinstance(item.get("address"), dict) else {}

        neighborhood = (
            _first_non_empty_str(item, ("neighborhood", "neighbourhood", "area", "zone"))
            or _first_non_empty_str(location_dict, ("neighborhood", "neighbourhood", "area", "zone"))
        )
        district = (
            _first_non_empty_str(item, ("district",))
            or _first_non_empty_str(location_dict, ("district",))
        )
        city = (
            _first_non_empty_str(item, ("city", "municipality"))
            or _first_non_empty_str(location_dict, ("city", "municipality"))
            or _first_non_empty_str(address_dict, ("city", "municipality"))
        )
        address_text = (
            item.get("address").strip()
            if isinstance(item.get("address"), str) and item["address"].strip()
            else _first_non_empty_str(location_dict, ("address", "street"))
            or _first_non_empty_str(address_dict, ("street", "full", "line1"))
        )

        raw_title = _first_non_empty_str(item, ("title", "name"))
        zone, municipality = infer_zone_and_municipality(
            f"{neighborhood} {district} {city} {address_text} {raw_title}",
            fallback_zone=default_zone,
        )

        title = raw_title or f"Habitación en {zone}"
        description = _first_non_empty_str(
            item, ("description", "about", "summary", "details", "room_description")
        )
        size_sqm = _extract_badi_size(item)
        latitude, longitude = _extract_badi_coordinates(item)
        image_urls = _extract_badi_images(item)

        attrs = extract_rental_attributes(title, description, "room")
        amenity_tokens = _collect_amenity_tokens(item)

        max_roommates: int | None = None
        for rm_key in ("roommates_count", "bedrooms", "total_rooms", "tenants_count"):
            if rm_key in item:
                parsed_rm = _as_non_negative_int(item.get(rm_key))
                if parsed_rm is not None:
                    max_roommates = parsed_rm
                    break
        if max_roommates is None:
            max_roommates = attrs["max_roommates"]  # type: ignore[assignment]

        has_private_bathroom: bool | None = None
        for bath_key in ("private_bathroom", "has_private_bathroom", "ensuite", "en_suite"):
            if bath_key in item:
                has_private_bathroom = _as_optional_bool(item.get(bath_key))
                if has_private_bathroom is not None:
                    break
        if has_private_bathroom is None and item.get("bathroom_type") is not None:
            has_private_bathroom = _as_optional_bool(item.get("bathroom_type"))
        if has_private_bathroom is None and any(
            tok in amenity_tokens
            for tok in ("private_bathroom", "private bathroom", "ensuite", "en suite", "bano privado")
        ):
            has_private_bathroom = True
        if has_private_bathroom is None:
            has_private_bathroom = attrs["has_private_bathroom"]  # type: ignore[assignment]

        has_terrace: bool | None = None
        for ter_key in ("has_terrace", "terrace", "has_balcony", "balcony"):
            if ter_key in item:
                has_terrace = _as_optional_bool(item.get(ter_key))
                if has_terrace is not None:
                    break
        if has_terrace is None and any(
            tok in amenity_tokens for tok in ("terrace", "terraza", "balcony", "balcon")
        ):
            has_terrace = True
        if has_terrace is None:
            has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

        has_elevator: bool | None = None
        for elev_key in ("has_elevator", "elevator", "lift"):
            if elev_key in item:
                has_elevator = _as_optional_bool(item.get(elev_key))
                if has_elevator is not None:
                    break
        if has_elevator is None and any(
            tok in amenity_tokens for tok in ("elevator", "lift", "ascensor")
        ):
            has_elevator = True
        if has_elevator is None:
            has_elevator = _extract_bool_from_text(
                f"{title} {description}", _ELEVATOR_POSITIVE, _ELEVATOR_NEGATIVE
            )

        is_furnished: bool | None = None
        for furn_key in ("is_furnished", "furnished"):
            if furn_key in item:
                is_furnished = _as_optional_bool(item.get(furn_key))
                if is_furnished is not None:
                    break
        if is_furnished is None and any(
            tok in amenity_tokens for tok in ("furnished", "amueblado", "amueblada")
        ):
            is_furnished = True
        if is_furnished is None:
            is_furnished = _extract_bool_from_text(
                f"{title} {description}", _FURNISHED_POSITIVE, _FURNISHED_NEGATIVE
            )

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="badi",
                url=url,
                title=title[:500],
                description=description[:2000],
                property_type="room",
                zone=zone,
                municipality=municipality,
                address=address_text or None,
                latitude=latitude,
                longitude=longitude,
                price=price,
                size_sqm=size_sqm,
                image_urls=image_urls,
                is_shared=True,
                max_roommates=max_roommates,
                has_private_bathroom=has_private_bathroom,
                has_terrace=has_terrace,
                has_elevator=has_elevator,
                is_furnished=is_furnished,
            )
        )

    return listings


def _find_card_for_link(link: Tag) -> Tag:
    """Walk up from a room anchor to its enclosing single-listing card element."""
    link_text = link.get_text(" ", strip=True)
    if extract_price(link_text) is not None and link.find("img") is not None:
        return link

    best: Tag = link
    current: Tag | None = link.parent if isinstance(link.parent, Tag) else None
    steps = 0
    while current is not None and steps < 5:
        if current.name in ("body", "html", "main"):
            break
        room_hrefs = {
            urljoin(_BADI_BASE_URL, str(a.get("href") or "").strip())
            for a in current.select('a[href*="/rooms/"], a[href*="/habitaciones/"]')
            if a.get("href")
        }
        if len(room_hrefs) > 1:
            break
        best = current
        if extract_price(current.get_text(" ", strip=True)) is not None and current.name in (
            "article",
            "li",
        ):
            break
        current = current.parent if isinstance(current.parent, Tag) else None
        steps += 1
    return best


def parse_badi_html(
    html: str, default_zone: str = "Madrid"
) -> list[RawListing]:
    """Parse Badi search HTML (`__NEXT_DATA__` JSON or room cards) into `RawListing` objects."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")

    next_data_script = soup.find("script", id="__NEXT_DATA__")
    if next_data_script is not None:
        raw_json = next_data_script.string or next_data_script.get_text()
        if raw_json and raw_json.strip():
            try:
                parsed = json.loads(raw_json)
                from_json = parse_badi_json(parsed, default_zone=default_zone)
                if from_json:
                    return from_json
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for link in soup.select('a[href*="/rooms/"], a[href*="/habitaciones/"]'):
        raw_href = str(link.get("href") or "").strip()
        if not raw_href:
            continue
        href = urljoin(_BADI_BASE_URL, raw_href)
        external_id = _extract_id_from_url(href)
        if external_id in seen_ids:
            continue

        card = _find_card_for_link(link)
        text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
        price = extract_price(text)
        if price is None or price <= 0:
            continue

        title_el = card.select_one("h1, h2, h3, h4, [class*='title']")
        raw_title = (
            re.sub(r"\s+", " ", title_el.get_text(" ", strip=True))
            if title_el is not None
            else re.sub(r"\s+", " ", link.get_text(" ", strip=True))
        )
        zone, municipality = infer_zone_and_municipality(
            f"{raw_title} {text}", fallback_zone=default_zone
        )
        title = raw_title or f"Habitación en {zone}"
        size_sqm = extract_sqm(text)
        image_urls = extract_image_urls_from_html_element(
            card, base_url=_BADI_BASE_URL, limit=8
        )
        attrs = extract_rental_attributes(title, text, "room")
        has_elevator = _extract_bool_from_text(
            text, _ELEVATOR_POSITIVE, _ELEVATOR_NEGATIVE
        )
        is_furnished = _extract_bool_from_text(
            text, _FURNISHED_POSITIVE, _FURNISHED_NEGATIVE
        )

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="badi",
                url=href,
                title=title[:500],
                description=text[:1500],
                property_type="room",
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                image_urls=image_urls,
                is_shared=True,
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
                has_elevator=has_elevator,
                is_furnished=is_furnished,
            )
        )

    return listings


class BadiConnector(BaseConnector):
    """Polite direct HTTP connector for Badi room-rental listings in Madrid."""

    name = "badi"

    def __init__(
        self,
        api_url: str = _BADI_API_URL,
        html_url: str = _BADI_HTML_URL,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.api_url = api_url
        self.html_url = html_url
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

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
                # 1. Try public JSON search endpoint first.
                try:
                    api_resp = client.get(
                        self.api_url,
                        params=_MADRID_SEARCH_PARAMS,
                        headers=_polite_headers(
                            settings, accept="application/json, text/plain, */*"
                        ),
                    )
                    if _is_blocked_response(api_resp.status_code, api_resp.text):
                        logger.warning(
                            "BadiConnector JSON endpoint blocked (HTTP %d); falling back to HTML.",
                            api_resp.status_code,
                        )
                    elif api_resp.is_success:
                        listings = parse_badi_json(api_resp.json())
                        if listings:
                            logger.info(
                                "BadiConnector parsed %d listings from JSON API.",
                                len(listings),
                            )
                            return listings
                        logger.info(
                            "BadiConnector JSON endpoint returned 0 listings; falling back to HTML."
                        )
                    else:
                        logger.warning(
                            "BadiConnector JSON endpoint returned HTTP %d; falling back to HTML.",
                            api_resp.status_code,
                        )
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning(
                        "BadiConnector JSON endpoint error (%s); falling back to HTML.",
                        exc,
                    )

                # 2. Fall back to HTML search page (__NEXT_DATA__ or room cards).
                html_resp = client.get(
                    self.html_url,
                    headers=_polite_headers(
                        settings,
                        accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    ),
                )
                if _is_blocked_response(html_resp.status_code, html_resp.text):
                    logger.warning(
                        "BadiConnector HTML fallback encountered HTTP %d / anti-bot protection; returning [].",
                        html_resp.status_code,
                    )
                    return []
                html_resp.raise_for_status()

                listings = parse_badi_html(html_resp.text)
                logger.info(
                    "BadiConnector parsed %d listings from HTML fallback.",
                    len(listings),
                )
                return listings
        except httpx.HTTPError as exc:
            logger.warning("BadiConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in BadiConnector: %s", exc)
            return []

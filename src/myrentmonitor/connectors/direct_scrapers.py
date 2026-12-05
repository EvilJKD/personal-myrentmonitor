"""Polite direct HTTP connectors for pisos.com and Fotocasa public pages."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_image_urls_from_html_element,
    extract_image_urls_from_payload,
    extract_price,
    extract_rental_attributes,
    extract_rooms,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_property_type,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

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

_PISOS_BASE_URL = "https://www.pisos.com"
_PISOS_MADRID_RENT_URL = "https://www.pisos.com/alquiler/pisos-madrid_capital_zona_urbana/"
_FOTOCASA_BASE_URL = "https://www.fotocasa.es"
_FOTOCASA_MADRID_RENT_URL = (
    "https://www.fotocasa.es/es/alquiler/viviendas/madrid-capital/todas-las-zonas/l"
)


def _is_blocked_response(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        return True
    sample = body[:4000].lower()
    return any(marker in sample for marker in _ANTIBOT_MARKERS)


def _polite_headers(settings: Settings) -> dict[str, str]:
    return {
        "User-Agent": settings.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    }


def _slug_id(url: str) -> str:
    match = re.search(r"(\d{5,})", url)
    if match:
        return match.group(1)
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def parse_pisos_com_html(
    html: str, default_zone: str = "Madrid"
) -> list[RawListing]:
    """Parse pisos.com search results HTML into normalized `RawListing` objects."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    cards = soup.select("div.ad-preview, article.ad-preview, div[data-ad-id]")
    for card in cards:
        text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
        price_el = card.select_one(".ad-preview__price, .price, [data-price]")
        price_text = price_el.get_text(" ", strip=True) if price_el else text
        price = extract_price(price_text) or extract_price(text)
        if price is None:
            continue

        link_el = card.select_one("a.ad-preview__title, a[href*='/alquilar/'], a[href]")
        if not link_el or not link_el.get("href"):
            continue
        href = urljoin(_PISOS_BASE_URL, str(link_el["href"]).strip())
        external_id = (
            str(card.get("data-id") or card.get("data-ad-id") or "").strip()
            or _slug_id(href)
        )
        if external_id in seen_ids:
            continue

        title = re.sub(r"\s+", " ", link_el.get_text(" ", strip=True))
        if not title:
            title = f"Alquiler pisos.com #{external_id}"

        subtitle_el = card.select_one(".ad-preview__subtitle, .location")
        subtitle = subtitle_el.get_text(" ", strip=True) if subtitle_el else ""
        desc_el = card.select_one(".ad-preview__description, p")
        description = (
            re.sub(r"\s+", " ", desc_el.get_text(" ", strip=True)) if desc_el else text
        )

        size_sqm = extract_sqm(text)
        rooms = extract_rooms(text)
        zone, municipality = infer_zone_and_municipality(
            f"{subtitle} {title}", fallback_zone=default_zone
        )
        prop_type = normalize_property_type(f"{title} {text}", rooms=rooms)
        image_urls = extract_image_urls_from_html_element(
            card, base_url=_PISOS_BASE_URL, limit=8
        )
        attrs = extract_rental_attributes(title, description, prop_type)

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="pisos_com",
                url=href,
                title=title[:500],
                description=description[:1500],
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                image_urls=image_urls,
                is_shared=bool(attrs["is_shared"]),
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings


def parse_fotocasa_json(
    data: dict[str, Any], default_zone: str = "Madrid"
) -> list[RawListing]:
    """Parse Fotocasa public JSON payload (`realEstates`) into `RawListing` objects."""
    items = data.get("realEstates") or data.get("items") or []
    if not isinstance(items, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for item in items:
        if not isinstance(item, dict):
            continue
        external_id = str(item.get("id") or "").strip()
        if not external_id or external_id in seen_ids:
            continue

        # Price may live in transactions[0].value[0] or directly in price
        price: float | None = None
        transactions = item.get("transactions")
        if isinstance(transactions, list) and transactions:
            values = transactions[0].get("value")
            if isinstance(values, list) and values:
                try:
                    price = float(values[0])
                except (TypeError, ValueError):
                    price = None
        if price is None and item.get("price") is not None:
            try:
                price = float(item["price"])
            except (TypeError, ValueError):
                price = None
        if price is None or price <= 0:
            continue

        detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
        rel_url = str(detail.get("es") or item.get("url") or "").strip()
        url = (
            urljoin(_FOTOCASA_BASE_URL, rel_url)
            if rel_url
            else f"{_FOTOCASA_BASE_URL}/es/alquiler/vivienda/madrid/{external_id}/d"
        )

        # Features list: [{"key": "surface", "value": [55]}, {"key": "rooms", "value": [1]}]
        size_sqm: float | None = None
        rooms: int | None = None
        bathrooms: int | None = None
        has_elevator: bool | None = None
        has_terrace: bool | None = None
        features = item.get("features")
        if isinstance(features, list):
            for feat in features:
                if not isinstance(feat, dict):
                    continue
                key = str(feat.get("key") or "").lower()
                vals = feat.get("value")
                first_val = vals[0] if isinstance(vals, list) and vals else vals
                if key == "surface" and isinstance(first_val, (int, float)) and first_val > 0:
                    size_sqm = float(first_val)
                elif key == "rooms" and isinstance(first_val, (int, float)) and first_val >= 0:
                    rooms = int(first_val)
                elif key == "bathrooms" and isinstance(first_val, (int, float)) and first_val >= 0:
                    bathrooms = int(first_val)
                elif key == "elevator" and isinstance(first_val, (int, bool)):
                    has_elevator = bool(first_val)
                elif key in ("terrace", "balcony") and isinstance(first_val, (int, bool)):
                    has_terrace = bool(first_val) or (has_terrace is True)

        address_obj = item.get("address") if isinstance(item.get("address"), dict) else {}
        location_obj = (
            address_obj.get("location")
            if isinstance(address_obj.get("location"), dict)
            else {}
        )
        district = str(location_obj.get("level7") or location_obj.get("level6") or "").strip()
        muni_raw = str(location_obj.get("level5") or "Madrid").strip()
        ubication = str(address_obj.get("ubication") or "").strip() or None

        zone, municipality = infer_zone_and_municipality(
            f"{district} {muni_raw} {ubication or ''}",
            fallback_zone=district or default_zone,
        )

        coords = (
            address_obj.get("coordinates")
            if isinstance(address_obj.get("coordinates"), dict)
            else {}
        )
        lat = coords.get("latitude")
        lon = coords.get("longitude")
        latitude = float(lat) if isinstance(lat, (int, float)) else None
        longitude = float(lon) if isinstance(lon, (int, float)) else None

        title = str(item.get("title") or f"Alquiler en {zone}").strip()
        description = str(item.get("description") or "").strip()
        subtype = str(item.get("subtypeId") or item.get("subtype") or "")
        prop_type = normalize_property_type(f"{subtype} {title}", rooms=rooms)
        image_urls = extract_image_urls_from_payload(
            item, base_url=_FOTOCASA_BASE_URL, limit=8
        )
        attrs = extract_rental_attributes(title, description, prop_type)
        if has_terrace is None:
            has_terrace = attrs["has_terrace"]  # type: ignore[assignment]

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="fotocasa_public",
                url=url,
                title=title[:500],
                description=description[:2000],
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                address=ubication,
                latitude=latitude,
                longitude=longitude,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                bathrooms=bathrooms,
                has_elevator=has_elevator,
                image_urls=image_urls,
                is_shared=bool(attrs["is_shared"]),
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=has_terrace,
            )
        )

    return listings


def parse_fotocasa_html(
    html: str, default_zone: str = "Madrid"
) -> list[RawListing]:
    """Parse Fotocasa public HTML page (embedded JSON or article cards)."""
    if not html:
        return []

    # 1. Try embedded __INITIAL_PROPS__ JSON payload.
    props_match = re.search(
        r"window\.__INITIAL_PROPS__\s*=\s*JSON\.parse\((['\"])(.+?)\1\);",
        html,
        re.DOTALL,
    )
    if props_match:
        try:
            raw_json = json.loads(f'"{props_match.group(2)}"')
            parsed = json.loads(raw_json)
            initial_search = parsed.get("initialSearch", {}).get("result", parsed)
            from_json = parse_fotocasa_json(initial_search, default_zone=default_zone)
            if from_json:
                return from_json
        except (json.JSONDecodeError, AttributeError):
            pass

    # 2. Fallback to HTML article cards.
    soup = BeautifulSoup(html, "html.parser")
    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for card in soup.select("article.re-CardPackMinimal, article.re-CardPackAdvance, article"):
        text = re.sub(r"\s+", " ", card.get_text(" ", strip=True))
        price = extract_price(text)
        if price is None:
            continue

        link_el = card.select_one("a[href*='/alquiler/'], a[href]")
        if not link_el or not link_el.get("href"):
            continue
        href = urljoin(_FOTOCASA_BASE_URL, str(link_el["href"]).strip())
        external_id = _slug_id(href)
        if external_id in seen_ids:
            continue

        title_el = card.select_one("h3, .re-CardTitle, a")
        title = (
            re.sub(r"\s+", " ", title_el.get_text(" ", strip=True))
            if title_el
            else f"Alquiler Fotocasa #{external_id}"
        )
        size_sqm = extract_sqm(text)
        rooms = extract_rooms(text)
        zone, municipality = infer_zone_and_municipality(
            f"{title} {text}", fallback_zone=default_zone
        )
        prop_type = normalize_property_type(f"{title} {text}", rooms=rooms)
        image_urls = extract_image_urls_from_html_element(
            card, base_url=_FOTOCASA_BASE_URL, limit=8
        )
        attrs = extract_rental_attributes(title, text, prop_type)

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="fotocasa_public",
                url=href,
                title=title[:500],
                description=text[:1500],
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                image_urls=image_urls,
                is_shared=bool(attrs["is_shared"]),
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=attrs["has_private_bathroom"],  # type: ignore[arg-type]
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings


class PisosComConnector(BaseConnector):
    """Polite direct HTTP scraper for pisos.com Madrid rental listings."""

    name = "pisos_com"

    def __init__(
        self,
        url: str = _PISOS_MADRID_RENT_URL,
        timeout: float = 15.0,
    ) -> None:
        self.url = url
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
                headers=_polite_headers(settings),
            ) as client:
                response = client.get(self.url)
                if _is_blocked_response(response.status_code, response.text):
                    logger.warning(
                        "PisosComConnector encountered HTTP %d / anti-bot protection; returning [].",
                        response.status_code,
                    )
                    return []
                response.raise_for_status()
                listings = parse_pisos_com_html(response.text)
                logger.info("PisosComConnector parsed %d listings.", len(listings))
                return listings
        except httpx.HTTPError as exc:
            logger.warning("PisosComConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in PisosComConnector: %s", exc)
            return []


class FotocasaPublicConnector(BaseConnector):
    """Polite direct HTTP scraper for Fotocasa public Madrid rental listings."""

    name = "fotocasa_public"

    def __init__(
        self,
        url: str = _FOTOCASA_MADRID_RENT_URL,
        timeout: float = 15.0,
    ) -> None:
        self.url = url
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
                headers=_polite_headers(settings),
            ) as client:
                response = client.get(self.url)
                if _is_blocked_response(response.status_code, response.text):
                    logger.warning(
                        "FotocasaPublicConnector encountered HTTP %d / anti-bot protection; returning [].",
                        response.status_code,
                    )
                    return []
                response.raise_for_status()

                content_type = response.headers.get("content-type", "").lower()
                if "application/json" in content_type:
                    listings = parse_fotocasa_json(response.json())
                else:
                    listings = parse_fotocasa_html(response.text)

                logger.info(
                    "FotocasaPublicConnector parsed %d listings.", len(listings)
                )
                return listings
        except httpx.HTTPError as exc:
            logger.warning("FotocasaPublicConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in FotocasaPublicConnector: %s", exc)
            return []

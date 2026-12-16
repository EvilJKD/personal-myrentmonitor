"""ScrapingBee-powered Idealista search HTML connector."""

from __future__ import annotations

import hashlib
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
    extract_price,
    extract_rental_attributes,
    extract_rooms,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_property_type,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

_IDEALISTA_BASE_URL = "https://www.idealista.com"
_SCRAPINGBEE_API_URL = "https://app.scrapingbee.com/api/v1/"

_IDEALISTA_FLATS_URL = "https://www.idealista.com/alquiler-viviendas/madrid-madrid/"
_IDEALISTA_ROOMS_URL = "https://www.idealista.com/alquiler-habitacion/madrid-madrid/"

_FLOOR_CHIP_RE = re.compile(
    r"\b(?:planta|bajo|atico|ático|entreplanta|s[oó]tano|floor)\b",
    re.IGNORECASE,
)


def _extract_id_from_href(href: str) -> str:
    match = re.search(r"/inmueble/(\d+)", href)
    if match:
        return match.group(1)
    digits = re.search(r"(\d{5,})", href)
    if digits:
        return digits.group(1)
    return hashlib.sha256(href.encode("utf-8")).hexdigest()[:16]


def parse_idealista_search_html(
    html: str,
    default_zone: str = "Madrid",
    default_property_type: PropertyTypeLiteral | None = None,
) -> list[RawListing]:
    """Parse Idealista search results HTML (from ScrapingBee) into RawListing items."""
    if not html:
        return []

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("article.item[data-element-id]")
    if not cards:
        cards = soup.select("article.item")

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for article in cards:
        link_el = article.select_one("a.item-link[href]") or article.select_one(
            "a[href*='/inmueble/']"
        )
        if not link_el or not link_el.get("href"):
            continue

        raw_href = str(link_el["href"]).strip()
        url = urljoin(_IDEALISTA_BASE_URL, raw_href)

        external_id = str(article.get("data-element-id") or "").strip()
        if not external_id:
            external_id = _extract_id_from_href(url)
        if external_id in seen_ids:
            continue

        title = re.sub(r"\s+", " ", link_el.get_text(" ", strip=True))
        if not title:
            title = f"Alquiler Idealista #{external_id}"

        card_text = re.sub(r"\s+", " ", article.get_text(" ", strip=True))
        price_el = article.select_one("span.item-price, .price-row .item-price")
        price_text = price_el.get_text(" ", strip=True) if price_el else card_text
        price = extract_price(price_text) or extract_price(card_text)
        if price is None:
            continue

        detail_chips = [
            re.sub(r"\s+", " ", chip.get_text(" ", strip=True))
            for chip in article.select("span.item-detail")
            if chip.get_text(strip=True)
        ]
        details_text = " ".join(detail_chips)

        size_sqm = extract_sqm(details_text) or extract_sqm(card_text)
        rooms = extract_rooms(details_text) or extract_rooms(title)

        floor: str | None = None
        has_elevator: bool | None = None
        for chip in detail_chips:
            lowered = chip.lower()
            if "con ascensor" in lowered:
                has_elevator = True
            elif "sin ascensor" in lowered:
                has_elevator = False
            if floor is None and _FLOOR_CHIP_RE.search(chip):
                floor = chip

        desc_el = article.select_one(".item-description, .description")
        desc_body = (
            re.sub(r"\s+", " ", desc_el.get_text(" ", strip=True)) if desc_el else ""
        )
        tag_texts = [
            re.sub(r"\s+", " ", tag.get_text(" ", strip=True))
            for tag in article.select("span.listing-tags")
            if tag.get_text(strip=True)
        ]

        ad_parts: list[str] = []
        if desc_body:
            ad_parts.append(desc_body)
        if tag_texts:
            ad_parts.append(f"Etiquetas: {', '.join(tag_texts)}.")

        is_pro_attr = str(article.get("data-is-professional-ad") or "").strip().lower()
        if is_pro_attr == "false":
            ad_parts.append("Anunciante: Particular (sin comisión de agencia).")
        elif is_pro_attr == "true":
            ad_parts.append("Anunciante: Agencia/Profesional.")

        description = " ".join(ad_parts).strip() or card_text

        zone, municipality = infer_zone_and_municipality(
            f"{title} {description}",
            fallback_zone=default_zone,
        )

        if default_property_type == "room" or "/alquiler-habitacion" in url.lower():
            prop_type: PropertyTypeLiteral = "room"
        else:
            prop_type = normalize_property_type(
                f"{title} {details_text} {description}",
                rooms=rooms,
            )

        image_urls = extract_image_urls_from_html_element(
            article, base_url=_IDEALISTA_BASE_URL
        )
        attrs = extract_rental_attributes(title, description, prop_type)

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="scrapingbee_idealista",
                url=url,
                title=title,
                description=description,
                property_type=prop_type,
                zone=zone,
                municipality=municipality,
                price=price,
                size_sqm=size_sqm,
                rooms=rooms,
                floor=floor,
                has_elevator=has_elevator,
                image_urls=image_urls,
                is_shared=attrs["is_shared"],
                max_roommates=attrs["max_roommates"],
                has_private_bathroom=attrs["has_private_bathroom"],
                has_terrace=attrs["has_terrace"],
            )
        )

    return listings


def build_idealista_search_urls(
    searches: list[SearchProfile],
    max_pages: int = 2,
) -> list[tuple[str, str, PropertyTypeLiteral | None]]:
    """Build Idealista search URLs to fetch via ScrapingBee, capped at `max_pages`."""
    limit = max(1, int(max_pages))
    enabled = [s for s in searches if s.enabled]

    want_rooms = False
    want_flats = False
    for profile in enabled:
        if not profile.property_types:
            want_rooms = True
            want_flats = True
            break
        for ptype in profile.property_types:
            if ptype == "room":
                want_rooms = True
            else:
                want_flats = True

    if not enabled or (not want_rooms and not want_flats):
        want_rooms = True
        want_flats = True

    targets: list[tuple[str, str, PropertyTypeLiteral | None]] = []
    if want_flats:
        targets.append((_IDEALISTA_FLATS_URL, "Madrid", None))
    if want_rooms:
        targets.append((_IDEALISTA_ROOMS_URL, "Madrid", "room"))

    return targets[:limit]


class ScrapingBeeIdealistaConnector(BaseConnector):
    """Fetches Idealista Madrid listings via ScrapingBee HTML API."""

    name = "scrapingbee_idealista"

    def is_configured(self, settings: Settings) -> bool:
        return bool(
            settings.scrapingbee_api_key and settings.scrapingbee_api_key.strip()
        )

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not self.is_configured(settings):
            logger.debug("ScrapingBeeIdealistaConnector not configured; skipping.")
            return []

        api_key = (settings.scrapingbee_api_key or "").strip()
        targets = build_idealista_search_urls(
            searches, max_pages=settings.scrapingbee_max_pages
        )

        results: list[RawListing] = []
        seen_ids: set[str] = set()

        try:
            with httpx.Client(timeout=45.0) as client:
                for target_url, default_zone, default_ptype in targets:
                    params: dict[str, Any] = {
                        "api_key": api_key,
                        "url": target_url,
                        "render_js": "true" if settings.scrapingbee_render_js else "false",
                        "country_code": settings.scrapingbee_country_code or "es",
                    }
                    if settings.scrapingbee_premium_proxy:
                        params["premium_proxy"] = "true"

                    try:
                        resp = client.get(_SCRAPINGBEE_API_URL, params=params)
                    except httpx.HTTPError as exc:
                        logger.warning(
                            "ScrapingBee request failed for %s: %s",
                            target_url,
                            type(exc).__name__,
                        )
                        continue

                    if resp.status_code != 200:
                        logger.warning(
                            "ScrapingBee returned HTTP %d for %s.",
                            resp.status_code,
                            target_url,
                        )
                        continue

                    parsed = parse_idealista_search_html(
                        resp.text,
                        default_zone=default_zone,
                        default_property_type=default_ptype,
                    )
                    for item in parsed:
                        if item.external_id not in seen_ids:
                            seen_ids.add(item.external_id)
                            results.append(item)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning(
                "Unexpected error in ScrapingBeeIdealistaConnector: %s",
                type(exc).__name__,
            )

        logger.info(
            "ScrapingBeeIdealistaConnector extracted %d Idealista listings.",
            len(results),
        )
        return results

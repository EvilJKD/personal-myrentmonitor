"""Multipart form search + detail HTML connector for Vivenio (vivenio.com) buildings in Madrid."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_image_urls_from_html_element,
    extract_price,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

VIVENIO_BASE_URL = "https://www.vivenio.com"
VIVENIO_SEARCH_API_URL = "https://www.vivenio.com/api/getSearchResults.php"

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_DETAIL_FETCHES = 30

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_VIVENIO_SPECIAL_LOCATIONS: tuple[tuple[str, tuple[str, str]], ...] = (
    ("villa de vallecas", ("Puente de Vallecas", "Madrid")),
    ("ensanche de vallecas", ("Puente de Vallecas", "Madrid")),
    ("aravaca", ("Moncloa-Aravaca", "Madrid")),
    ("valdebebas", ("Hortaleza", "Madrid")),
    ("sanchinarro", ("Hortaleza", "Madrid")),
    ("las tablas", ("Fuencarral-El Pardo", "Madrid")),
    ("montecarmelo", ("Fuencarral-El Pardo", "Madrid")),
    ("mendez alvaro", ("Arganzuela", "Madrid")),
    ("arganda del rey", ("Arganda del Rey", "Arganda del Rey")),
    ("valdemoro", ("Valdemoro", "Valdemoro")),
    ("colmenar viejo", ("Colmenar Viejo", "Colmenar Viejo")),
    ("torrelodones", ("Torrelodones", "Torrelodones")),
    ("aranjuez", ("Aranjuez", "Aranjuez")),
    ("navalcarnero", ("Navalcarnero", "Navalcarnero")),
    ("villalbilla", ("Villalbilla", "Villalbilla")),
    ("paracuellos de jarama", ("Paracuellos de Jarama", "Paracuellos de Jarama")),
)

_BEDROOM_PHRASE_RE = re.compile(
    r"(\d+(?:\s*(?:,|y|-|a)\s*\d+)*)\s*(?:dormitorios?|habitaciones?|hab\.?|br)\b",
    re.IGNORECASE,
)
_STUDIO_RE = re.compile(r"\b(?:estudios?|studio|loft)\b", re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^)]+)\)")
_GMAPS_LATLNG_RE = re.compile(
    r"""["']?lat["']?\s*:\s*(-?\d+(?:\.\d+)?)\s*,\s*["']?lng["']?\s*:\s*(-?\d+(?:\.\d+)?)""",
    re.IGNORECASE,
)
_SQM_ALL_RE = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*m(?:²|2\b)", re.IGNORECASE)
_M2_SPACE_RE = re.compile(r"m\s+2\b", re.IGNORECASE)


def _vivenio_headers(settings: Settings, *, accept: str) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": accept,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{VIVENIO_BASE_URL}/edificios",
    }


def _unit_fingerprint(source: str, external_id: str) -> str:
    return hashlib.sha256(f"{source}:{external_id}".encode("utf-8")).hexdigest()[:32]


def build_vivenio_search_form(
    id_province: str = "28",
) -> dict[str, tuple[None, str]]:
    """Build the 6-field `(None, value)` multipart/form-data payload for Vivenio."""
    return {
        "lang": (None, "es"),
        "reduced": (None, "1"),
        "idProvince": (None, str(id_province)),
        "locality": (None, "all"),
        "rooms": (None, "0"),
        "maxPrice": (None, "all"),
    }


def _extract_min_rooms_and_type(text: str) -> tuple[PropertyTypeLiteral, int | None]:
    cleaned = strip_accents(text or "")
    if _STUDIO_RE.search(cleaned):
        return "studio", 0

    counts: list[int] = []
    for match in _BEDROOM_PHRASE_RE.finditer(cleaned):
        for num_str in re.findall(r"\d+", match.group(1)):
            num = int(num_str)
            if num >= 0:
                counts.append(num)

    if counts:
        min_rooms = min(counts)
        if min_rooms == 0:
            return "studio", 0
        if min_rooms == 1:
            return "1br", 1
        if min_rooms == 2:
            return "2br", 2
        return "other", min_rooms

    return "other", None


def _resolve_vivenio_zone_and_municipality(
    location_text: str,
    title: str,
) -> tuple[str, str]:
    combined_norm = strip_accents(f"{location_text} {title}")
    for key, target in _VIVENIO_SPECIAL_LOCATIONS:
        if re.search(rf"\b{re.escape(key)}\b", combined_norm):
            return target

    paren_match = _PAREN_RE.search(location_text or "")
    paren_text = paren_match.group(1).strip() if paren_match else ""
    hint = " ".join(part for part in (paren_text, location_text, title) if part)
    return infer_zone_and_municipality(hint, fallback_zone="Madrid")


def _extract_slug_and_url(card: Any) -> tuple[str, str] | None:
    link_el = card.select_one("a[href*='/edificio/']") or card.select_one("a[href]")
    if link_el is None:
        return None
    href = str(link_el.get("href") or "").strip()
    if not href:
        return None

    full_url = urljoin(VIVENIO_BASE_URL, href)
    path = urlsplit(full_url).path.strip("/")
    if not path:
        return None

    if "edificio/" in path:
        slug = path.split("edificio/", 1)[1].strip("/").split("/")[0]
    else:
        slug = path.split("/")[-1]

    slug = slug.strip()
    if not slug:
        return None
    canonical_url = f"{VIVENIO_BASE_URL}/{path}"
    return slug, canonical_url


def _is_available_card(card: Any, card_text: str) -> bool:
    status_el = card.select_one(
        ".miniCard__status, .miniCard__badge, .status, .badge, "
        ".availability, [class*='status'], [class*='disponib']"
    )
    status_text = (
        re.sub(r"\s+", " ", status_el.get_text(" ", strip=True)).strip()
        if status_el is not None
        else card_text
    )
    norm_status = strip_accents(status_text)
    if "no disponible" in norm_status:
        return False
    return "disponible" in norm_status


def _is_madrid_card(card: Any) -> bool:
    state_el = card.select_one(".state, [class*='state']")
    if state_el is None:
        return True
    state_text = re.sub(r"\s+", " ", state_el.get_text(" ", strip=True)).strip()
    if not state_text:
        return True
    return strip_accents(state_text) in ("madrid", "comunidad de madrid")


def _extract_card_location(card: Any, title_raw: str) -> str:
    loc_parts: list[str] = []
    city_el = card.select_one(".city")
    zone_el = card.select_one(".zone")
    for el in (city_el, zone_el):
        if el is not None:
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if txt and txt not in loc_parts:
                loc_parts.append(txt)

    if not loc_parts:
        for el in card.select(
            ".miniCard__location, .miniCard__locality, .location, .locality, "
            "[class*='location'], [class*='localidad']"
        ):
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if txt and txt not in loc_parts:
                loc_parts.append(txt)

    if not loc_parts:
        for sub in card.find_all(["p", "span", "div"], recursive=True):
            classes = sub.get("class") or []
            if any(c in ("state", "status", "promotion", "property") for c in classes):
                continue
            sub_txt = re.sub(r"\s+", " ", sub.get_text(" ", strip=True)).strip()
            if (
                sub_txt
                and sub_txt != title_raw
                and len(sub_txt) <= 80
                and ("madrid" in strip_accents(sub_txt) or "(" in sub_txt)
                and "€" not in sub_txt
                and sub_txt not in loc_parts
            ):
                loc_parts.append(sub_txt)

    return " ".join(loc_parts).strip()


def _detect_attributes(
    title: str,
    text: str,
    property_type: PropertyTypeLiteral,
) -> tuple[bool | None, bool | None, bool | None]:
    """Extract `(has_elevator, is_furnished, has_terrace)` with negative precedence & plurals."""
    attrs = extract_rental_attributes(title, text, property_type)
    norm = strip_accents(text)

    has_elevator: bool | None = None
    if re.search(r"\bsin\s+ascensor(?:es)?\b", norm):
        has_elevator = False
    elif re.search(r"\b(?:ascensor(?:es)?|elevators?)\b", norm):
        has_elevator = True

    is_furnished: bool | None = None
    if re.search(r"\b(?:sin\s+amueblar|no\s+amueblad[oa]s?|unfurnished)\b", norm):
        is_furnished = False
    elif re.search(r"\b(?:amueblad[oa]s?|furnished)\b", norm):
        is_furnished = True

    has_terrace: bool | None = None
    if re.search(
        r"\bsin\s+(?:terrazas?|balcon(?:es)?)\b|\bno\s+tiene\s+(?:terrazas?|balcon(?:es)?)\b|\bno\s+(?:terrace|balcony)\b",
        norm,
    ):
        has_terrace = False
    elif re.search(
        r"\b(?:terrazas?|balcon(?:es)?|patios?|aticos?|terraces?|balcon(?:y|ies)|solarium)\b",
        norm,
    ):
        has_terrace = True
    elif attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])

    return has_elevator, is_furnished, has_terrace


def parse_vivenio_search_html(html: str) -> list[RawListing]:
    """Parse Vivenio `getSearchResults.php` HTML `data` string into available `RawListing`s."""
    if not html or not isinstance(html, str):
        return []

    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(".miniCard")
    if not cards:
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for card in cards:
        raw_text = re.sub(r"\s+", " ", card.get_text(" ", strip=True)).strip()
        summary_text = _M2_SPACE_RE.sub("m2", raw_text)

        if not _is_available_card(card, summary_text):
            continue
        if not _is_madrid_card(card):
            continue

        slug_info = _extract_slug_and_url(card)
        if slug_info is None:
            continue
        slug, url = slug_info
        if slug in seen_ids:
            continue

        price_el = card.select_one(".miniCard__price, .price, [class*='price'], [class*='precio']")
        price_text = (
            re.sub(r"\s+", " ", price_el.get_text(" ", strip=True)).strip()
            if price_el is not None
            else ""
        )
        price = extract_price(price_text) or extract_price(summary_text)
        if price is None or not math.isfinite(price) or price <= 0:
            continue

        title_el = card.select_one(
            ".miniCard__title, .promotion, .title, h2, h3, h4, [class*='title']"
        )
        title_raw = (
            re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)).strip()
            if title_el is not None
            else ""
        )
        if not title_raw:
            title_raw = slug.replace("-", " ").strip().title()

        location_text = _extract_card_location(card, title_raw)

        zone, municipality = _resolve_vivenio_zone_and_municipality(
            location_text=location_text,
            title=title_raw,
        )
        property_type, rooms = _extract_min_rooms_and_type(summary_text)
        size_sqm = extract_sqm(summary_text)
        if size_sqm is not None and (not math.isfinite(size_sqm) or size_sqm <= 0):
            size_sqm = None

        image_urls = extract_image_urls_from_html_element(
            card, base_url=VIVENIO_BASE_URL, limit=8
        )

        has_elevator, is_furnished, has_terrace = _detect_attributes(
            title_raw, summary_text, property_type
        )

        desc_parts: list[str] = []
        if location_text:
            desc_parts.append(f"Ubicación: {location_text}.")
        if summary_text:
            desc_parts.append(summary_text)
        description = " ".join(desc_parts).strip()

        title = (
            f"{title_raw} · {location_text}"
            if location_text and strip_accents(location_text) not in strip_accents(title_raw)
            else title_raw
        )

        try:
            listing = RawListing(
                external_id=slug,
                source="vivenio",
                url=url,
                title=title[:500],
                description=description[:2000],
                property_type=property_type,
                zone=zone,
                municipality=municipality,
                address=location_text[:500] if location_text else None,
                price=round(price, 2),
                size_sqm=size_sqm,
                rooms=rooms,
                has_elevator=has_elevator,
                is_furnished=is_furnished,
                image_urls=image_urls,
                is_shared=False,
                max_roommates=None,
                has_private_bathroom=True,
                has_terrace=has_terrace,
                fingerprint=_unit_fingerprint("vivenio", slug),
            )
        except (ValidationError, ValueError, TypeError) as exc:
            logger.debug("Skipping malformed Vivenio card %s: %s", slug, exc)
            continue

        seen_ids.add(slug)
        listings.append(listing)

    return listings


def enrich_vivenio_listing_from_detail_html(
    html: str,
    base_listing: RawListing,
) -> RawListing:
    """Enrich a Vivenio `RawListing` using `/edificio/{slug}` detail page HTML."""
    if not html or not html.strip():
        return base_listing

    latitude = base_listing.latitude
    longitude = base_listing.longitude
    coord_match = _GMAPS_LATLNG_RE.search(html)
    if coord_match:
        try:
            lat = float(coord_match.group(1))
            lng = float(coord_match.group(2))
            if math.isfinite(lat) and -90.0 <= lat <= 90.0:
                latitude = lat
            if math.isfinite(lng) and -180.0 <= lng <= 180.0:
                longitude = lng
        except ValueError:
            pass

    soup = BeautifulSoup(html, "html.parser")

    promo_imgs: list[str] = []
    other_imgs: list[str] = []
    for img in soup.find_all("img"):
        width = str(img.get("width") or "").strip()
        height = str(img.get("height") or "").strip()
        if width.isdigit() and int(width) <= 20:
            continue
        if height.isdigit() and int(height) <= 20:
            continue
        for attr in ("data-src", "data-lazy", "data-original", "src"):
            val = img.get(attr)
            if isinstance(val, str) and val.strip():
                cleaned_url = val.strip()
                if "resources/promotions/" in cleaned_url.lower():
                    promo_imgs.append(cleaned_url)
                else:
                    other_imgs.append(cleaned_url)
                break

    merged_images = normalize_image_urls(
        promo_imgs + list(base_listing.image_urls) + other_imgs,
        base_url=VIVENIO_BASE_URL,
        limit=8,
    )

    info_blocks = soup.select(".infoBlock")
    info_texts: list[str] = []
    for block in info_blocks:
        txt = _M2_SPACE_RE.sub(
            "m2", re.sub(r"\s+", " ", block.get_text(" ", strip=True)).strip()
        )
        if txt and txt not in info_texts:
            info_texts.append(txt)
    info_combined = " | ".join(info_texts)

    size_sqm = base_listing.size_sqm
    if size_sqm is None and info_combined:
        sqm_candidates: list[float] = []
        for m in _SQM_ALL_RE.finditer(info_combined):
            try:
                val = float(m.group(1).replace(",", "."))
                if math.isfinite(val) and val > 0:
                    sqm_candidates.append(val)
            except ValueError:
                continue
        if sqm_candidates:
            size_sqm = min(sqm_candidates)

    address = base_listing.address
    addr_el = soup.select_one(
        ".address, .direccion, [class*='address'], [class*='ubicacion']"
    )
    if addr_el is not None:
        addr_txt = re.sub(r"\s+", " ", addr_el.get_text(" ", strip=True)).strip()
        if addr_txt and len(addr_txt) <= 300:
            address = addr_txt[:500]

    for noise in soup.select("script, style, noscript, nav, footer, header"):
        noise.decompose()
    main_el = soup.select_one("main") or soup.body or soup
    page_text = _M2_SPACE_RE.sub(
        "m2", re.sub(r"\s+", " ", main_el.get_text(" ", strip=True)).strip()
    )

    desc_parts: list[str] = []
    if base_listing.description:
        desc_parts.append(base_listing.description)
    if info_combined and info_combined not in (base_listing.description or ""):
        desc_parts.append(f"Tipologías: {info_combined}.")
    full_description = " ".join(desc_parts).strip()[:2000]

    attr_text = f"{info_combined} {page_text}".strip()
    det_elevator, det_furnished, det_terrace = _detect_attributes(
        base_listing.title, attr_text, base_listing.property_type
    )

    has_terrace = base_listing.has_terrace
    if has_terrace is None and det_terrace is not None:
        has_terrace = det_terrace

    has_elevator = det_elevator if det_elevator is not None else base_listing.has_elevator
    is_furnished = det_furnished if det_furnished is not None else base_listing.is_furnished

    return base_listing.model_copy(
        update={
            "latitude": latitude,
            "longitude": longitude,
            "size_sqm": size_sqm,
            "address": address,
            "image_urls": merged_images,
            "has_terrace": has_terrace,
            "has_elevator": has_elevator,
            "is_furnished": is_furnished,
            "description": full_description,
        }
    )


def _matches_profile(listing: RawListing, profile: SearchProfile) -> bool:
    """Return True if `listing` satisfies the filters of `profile`."""
    if profile.property_types and listing.property_type not in profile.property_types:
        return False

    is_shared_listing = listing.is_shared is True or listing.property_type == "room"
    if profile.living_arrangement == "shared" and not is_shared_listing:
        return False
    if profile.living_arrangement == "entire_place" and is_shared_listing:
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


class VivenioConnector(BaseConnector):
    """Multipart form search + detail HTML connector for Vivenio Madrid buildings."""

    name = "vivenio"

    def __init__(
        self,
        search_url: str = VIVENIO_SEARCH_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        fetch_details: bool = True,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
    ) -> None:
        self.search_url = search_url
        self.timeout = timeout
        self.fetch_details = fetch_details
        self.max_detail_fetches = max(0, int(max_detail_fetches))

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        json_headers = _vivenio_headers(settings, accept="application/json, */*")
        html_headers = _vivenio_headers(
            settings,
            accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        )

        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                resp = client.post(
                    self.search_url,
                    files=build_vivenio_search_form(id_province="28"),
                    headers=json_headers,
                )
                if not resp.is_success:
                    logger.warning(
                        "VivenioConnector search returned HTTP %d.",
                        resp.status_code,
                    )
                    return []

                payload = resp.json()
                if not isinstance(payload, dict):
                    return []
                html_data = payload.get("data")
                if not isinstance(html_data, str) or not html_data.strip():
                    return []

                base_listings = parse_vivenio_search_html(html_data)
                if not base_listings:
                    return []

                enriched: list[RawListing] = []
                if self.fetch_details and self.max_detail_fetches > 0:
                    fetches_done = 0
                    for listing in base_listings:
                        if fetches_done < self.max_detail_fetches and listing.url:
                            fetches_done += 1
                            try:
                                det_resp = client.get(
                                    listing.url, headers=html_headers
                                )
                                if det_resp.is_success:
                                    enriched.append(
                                        enrich_vivenio_listing_from_detail_html(
                                            det_resp.text, listing
                                        )
                                    )
                                    continue
                            except (httpx.HTTPError, ValueError) as exc:
                                logger.debug(
                                    "VivenioConnector detail fetch failed for %s: %s",
                                    listing.url,
                                    exc,
                                )
                        enriched.append(listing)
                else:
                    enriched = base_listings

                if enabled_profiles:
                    results = [
                        listing
                        for listing in enriched
                        if any(
                            _matches_profile(listing, prof)
                            for prof in enabled_profiles
                        )
                    ]
                else:
                    results = enriched

                logger.info(
                    "VivenioConnector fetched %d/%d Madrid buildings.",
                    len(results),
                    len(enriched),
                )
                return results
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("VivenioConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in VivenioConnector: %s", exc)
            return []

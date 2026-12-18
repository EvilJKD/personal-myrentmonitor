"""Direct JSON search + detail enrichment connector for MadridEasy listings (rooms & apartments)."""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import date
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

MADRIDEASY_BASE_URL = "https://madrideasy.com"
MADRIDEASY_SEARCH_API_URL = "https://madrideasy.com/es/search"
_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_PAGES = 3
_DEFAULT_MAX_DETAIL_FETCHES = 40

_MONTHS_MAP: dict[str, int] = {
    "jan": 1, "ene": 1, "enero": 1, "january": 1,
    "feb": 2, "febrero": 2, "february": 2,
    "mar": 3, "marzo": 3, "march": 3,
    "apr": 4, "abr": 4, "abril": 4, "april": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "junio": 6, "june": 6,
    "jul": 7, "julio": 7, "july": 7,
    "aug": 8, "ago": 8, "agosto": 8, "august": 8,
    "sep": 9, "sept": 9, "septiembre": 9, "september": 9,
    "oct": 10, "octubre": 10, "october": 10,
    "nov": 11, "noviembre": 11, "november": 11,
    "dec": 12, "dic": 12, "diciembre": 12, "december": 12,
}

_ROOMS_BATHS_RE = re.compile(
    r"(\d+)\s*hab(?:s|itacion(?:es)?)?[^0-9]{0,12}(\d+)\s*ba[nñ]o",
    re.IGNORECASE,
)
_ROOMS_ONLY_RE = re.compile(r"(\d+)\s*hab(?:s|itacion(?:es)?)?", re.IGNORECASE)
_BATHS_ONLY_RE = re.compile(r"(\d+)\s*ba[nñ]o", re.IGNORECASE)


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


def _clean_listing_url(href: str) -> str:
    """Resolve relative MadridEasy href and strip search tracking query params."""
    full = urljoin(MADRIDEASY_BASE_URL, href.strip())
    parts = urlsplit(full)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _parse_madrideasy_availability(text: str | None) -> date | None:
    """Parse `.propcard__availability` strings such as 'Disponible Aug, 1 2027' or 'Disponible'."""
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return None

    iso_match = re.search(r"(\d{4})-(\d{2})-(\d{2})", cleaned)
    if iso_match:
        try:
            return date(
                int(iso_match.group(1)),
                int(iso_match.group(2)),
                int(iso_match.group(3)),
            )
        except ValueError:
            return None

    dmy_match = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", cleaned)
    if dmy_match:
        try:
            return date(
                int(dmy_match.group(3)),
                int(dmy_match.group(2)),
                int(dmy_match.group(1)),
            )
        except ValueError:
            return None

    lowered = strip_accents(cleaned)

    # Format: "Disponible Aug, 1 2027" / "Available Oct 15, 2026"
    eng_match = re.search(
        r"\b([a-z]{3,10})[,.]?\s+(\d{1,2})[,.]?\s+(\d{4})\b",
        lowered,
    )
    if eng_match:
        month = _MONTHS_MAP.get(eng_match.group(1))
        day = int(eng_match.group(2))
        year = int(eng_match.group(3))
        if month is not None:
            try:
                return date(year, month, day)
            except ValueError:
                return None

    # Format: "Disponible 15 Ene 2027" / "15 de agosto de 2027"
    es_match = re.search(
        r"\b(\d{1,2})\s+(?:de\s+)?([a-z]{3,10})(?:\s+(?:de\s+)?(\d{4}))?\b",
        lowered,
    )
    if es_match:
        day = int(es_match.group(1))
        month = _MONTHS_MAP.get(es_match.group(2))
        year = int(es_match.group(3)) if es_match.group(3) else date.today().year
        if month is not None:
            try:
                return date(year, month, day)
            except ValueError:
                return None

    if "disponible" in lowered or "available" in lowered:
        return date.today()

    return None


def _parse_rooms_bathrooms(text: str) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    both = _ROOMS_BATHS_RE.search(text)
    if both:
        return int(both.group(1)), int(both.group(2))
    r_m = _ROOMS_ONLY_RE.search(text)
    b_m = _BATHS_ONLY_RE.search(text)
    return (
        int(r_m.group(1)) if r_m else None,
        int(b_m.group(1)) if b_m else None,
    )


def _flatten_items(raw_items: Any) -> list[tuple[dict[str, Any], int]]:
    """Flatten MadridEasy `items` (groups of room dicts or single flat dicts) with group size."""
    flattened: list[tuple[dict[str, Any], int]] = []
    if isinstance(raw_items, dict):
        iterable = list(raw_items.values())
    elif isinstance(raw_items, list):
        iterable = raw_items
    else:
        return flattened

    for entry in iterable:
        if isinstance(entry, list):
            dicts = [sub for sub in entry if isinstance(sub, dict)]
            group_size = len(dicts)
            for sub in dicts:
                flattened.append((sub, group_size))
        elif isinstance(entry, dict):
            flattened.append((entry, 1))
    return flattened


def _classify_madrideasy_type(
    category: str | None,
    room_number: str,
    href: str,
    title: str,
    rooms_count: int | None,
) -> tuple[PropertyTypeLiteral, bool]:
    cat = (category or "").strip().upper()
    lower_href = href.lower()

    if cat == "RM" or room_number or "/habitacion-en-alquiler/" in lower_href:
        return "room", True

    if cat == "AP" or "/piso-en-alquiler/" in lower_href:
        if re.search(r"\b(?:estudio|studio|loft)\b", strip_accents(title)):
            return "studio", False
        if rooms_count is not None:
            if rooms_count == 0:
                return "studio", False
            if rooms_count == 1:
                return "1br", False
            if rooms_count == 2:
                return "2br", False
            return "other", False
        inferred = normalize_property_type(title)
        return (inferred if inferred != "room" else "other"), False

    inferred = normalize_property_type(title, rooms=rooms_count)
    return inferred, (inferred == "room")


def parse_madrideasy_search_response(
    payload: Any, default_zone: str = "Madrid"
) -> tuple[list[RawListing], bool]:
    """Parse `GET /es/search?output=json` payload into `(listings, has_next_page)`."""
    if not isinstance(payload, dict):
        return [], False

    paging = payload.get("paging")
    has_next = bool(paging.get("nextPage")) if isinstance(paging, dict) else False

    entries = _flatten_items(payload.get("items"))
    if not entries:
        return [], has_next

    listings: list[RawListing] = []
    seen_ids: set[str] = set()

    for item, group_size in entries:
        raw_id = item.get("id")
        if raw_id is None or isinstance(raw_id, (bool, dict, list)):
            continue
        external_id = str(raw_id).strip()
        if not external_id or external_id in seen_ids:
            continue

        price = _as_finite_float(item.get("price"))
        if price is None or price <= 0:
            continue

        raw_title = str(item.get("title_es") or item.get("title") or "").strip()
        room_number = str(item.get("room_number") or "").strip()
        latitude = _as_finite_float(item.get("lat"))
        longitude = _as_finite_float(item.get("lng"))

        card_html = str(item.get("property_card_html") or "")
        soup = BeautifulSoup(card_html, "html.parser") if card_html else None
        propcard = soup.select_one(".propcard") if soup else None

        category: str | None = None
        if propcard and propcard.get("data-ecommerce-tracking"):
            try:
                tracking = json.loads(str(propcard["data-ecommerce-tracking"]))
                if isinstance(tracking, dict):
                    category = tracking.get("item_category")
            except (json.JSONDecodeError, TypeError, ValueError):
                pass

        raw_picture_urls: list[str] = []
        if propcard and propcard.get("data-pictures"):
            try:
                pics = json.loads(str(propcard["data-pictures"]))
                if isinstance(pics, list):
                    raw_picture_urls = [str(p) for p in pics if isinstance(p, str)]
            except (json.JSONDecodeError, TypeError, ValueError):
                pass
        if not raw_picture_urls and soup is not None:
            for img in soup.select("img.propcard__picture"):
                src = img.get("src")
                if isinstance(src, str) and src.strip():
                    raw_picture_urls.append(src.strip())
        image_urls = normalize_image_urls(
            raw_picture_urls, base_url=MADRIDEASY_BASE_URL, limit=8
        )

        link_el = soup.select_one("a.stretched-link[href], a[href*='-en-alquiler/']") if soup else None
        href = str(link_el.get("href") or "").strip() if link_el else ""
        url = _clean_listing_url(href) if href else f"{MADRIDEASY_BASE_URL}/es/search"

        loc_el = soup.select_one(".propcard__location") if soup else None
        loc_text = re.sub(r"\s+", " ", loc_el.get_text(" ", strip=True)).strip() if loc_el else ""

        rooms_el = soup.select_one(".propcard__rooms") if soup else None
        rooms_text = re.sub(r"\s+", " ", rooms_el.get_text(" ", strip=True)).strip() if rooms_el else ""
        parsed_rooms, parsed_baths = _parse_rooms_bathrooms(rooms_text)

        avail_el = soup.select_one(".propcard__availability") if soup else None
        avail_text = re.sub(r"\s+", " ", avail_el.get_text(" ", strip=True)).strip() if avail_el else ""
        available_from = _parse_madrideasy_availability(avail_text)

        property_type, is_shared = _classify_madrideasy_type(
            category=category,
            room_number=room_number,
            href=url,
            title=raw_title,
            rooms_count=parsed_rooms,
        )

        zone, municipality = infer_zone_and_municipality(
            f"{loc_text} {raw_title}", fallback_zone=default_zone
        )

        if is_shared and room_number and f"#{room_number}" not in raw_title:
            title = f"{raw_title} · Hab. #{room_number}" if raw_title else f"Habitación #{room_number} en {zone}"
        else:
            title = raw_title or (
                f"Habitación en {zone}" if is_shared else f"Piso completo en {zone}"
            )

        desc_parts: list[str] = []
        if loc_text:
            desc_parts.append(loc_text + ".")
        if rooms_text:
            desc_parts.append(rooms_text + ".")
        if avail_text:
            desc_parts.append(avail_text + ".")

        max_roommates: int | None = None
        if is_shared and group_size > 1:
            max_roommates = group_size

        seen_ids.add(external_id)
        listings.append(
            RawListing(
                external_id=external_id,
                source="madrideasy",
                url=url,
                title=title[:500],
                description=" ".join(desc_parts).strip()[:2000],
                property_type=property_type,
                zone=zone,
                municipality=municipality,
                address=raw_title or None,
                latitude=latitude,
                longitude=longitude,
                price=price,
                rooms=1 if is_shared else parsed_rooms,
                bathrooms=parsed_baths,
                image_urls=image_urls,
                is_shared=is_shared,
                max_roommates=max_roommates,
                has_private_bathroom=True if not is_shared else None,
                available_from=available_from,
            )
        )

    return listings, has_next


def parse_madrideasy_detail_html(
    html: str, base_listing: RawListing
) -> RawListing:
    """Enrich a `RawListing` from a MadridEasy property/room detail HTML page."""
    if not html:
        return base_listing

    soup = BeautifulSoup(html, "html.parser")

    summary_text = ""
    neighborhood_text = ""
    utilities_text = ""

    for h in soup.find_all(["h2", "h3", "h4"]):
        heading = strip_accents(re.sub(r"\s+", " ", h.get_text(" ", strip=True)))
        sib = h.find_next_sibling()
        sib_txt = re.sub(r"\s+", " ", sib.get_text(" ", strip=True)).strip() if sib else ""
        if not sib_txt:
            continue
        if "resumen de piso" in heading or "resumen de la propiedad" in heading:
            summary_text = sib_txt
        elif "resumen del barrio" in heading:
            neighborhood_text = sib_txt
        elif "estimado de gastos" in heading:
            utilities_text = sib_txt

    amenity_tokens: set[str] = set()
    amenity_labels: list[str] = []
    for el in soup.select("[class*='amenit']"):
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if txt and len(txt) < 60:
            norm = strip_accents(txt)
            if norm not in amenity_tokens:
                amenity_tokens.add(norm)
                amenity_labels.append(txt)

    desc_parts: list[str] = []
    if summary_text:
        desc_parts.append(summary_text)
    if utilities_text:
        desc_parts.append(utilities_text)
    if neighborhood_text:
        desc_parts.append(neighborhood_text)
    if amenity_labels:
        desc_parts.append("Comodidades: " + ", ".join(amenity_labels[:20]) + ".")
    if base_listing.description:
        desc_parts.append(base_listing.description)

    full_description = " ".join(desc_parts).strip()

    combined_norm = strip_accents(f"{base_listing.title} {full_description}")
    attrs = extract_rental_attributes(
        base_listing.title, full_description, base_listing.property_type
    )

    has_private_bathroom = base_listing.has_private_bathroom
    if base_listing.is_shared:
        if any("bano privado" in tok or "private bath" in tok for tok in amenity_tokens):
            has_private_bathroom = True
        elif attrs["has_private_bathroom"] is not None:
            has_private_bathroom = bool(attrs["has_private_bathroom"])

    has_terrace = base_listing.has_terrace
    if any(tok in ("terraza", "balcon", "jardin", "patio") or "terraza" in tok or "balcon" in tok for tok in amenity_tokens):
        has_terrace = True
    elif attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])

    has_elevator = base_listing.has_elevator
    if any("ascensor" in tok or "elevator" in tok for tok in amenity_tokens):
        has_elevator = True
    elif re.search(r"\bsin\s+ascensor\b", combined_norm):
        has_elevator = False
    elif re.search(r"\bascensor\b", combined_norm):
        has_elevator = True

    is_furnished = base_listing.is_furnished
    if (
        any("amueblad" in tok or "furnished" in tok for tok in amenity_tokens)
        or (
            any("ropero" in tok or "armario" in tok for tok in amenity_tokens)
            and any("escritorio" in tok or "silla" in tok for tok in amenity_tokens)
        )
        or re.search(r"\b(?:amueblad[oa]|completamente\s+equipad[oa])\b", combined_norm)
    ):
        is_furnished = True

    size_sqm = base_listing.size_sqm or extract_sqm(full_description)

    max_roommates = base_listing.max_roommates
    if base_listing.is_shared:
        if attrs["max_roommates"] is not None:
            max_roommates = int(attrs["max_roommates"])
        else:
            apt_match = re.search(
                r"\b(?:apartamento|piso|vivienda|casa)(?:\s+[a-z0-9]+){0,3}\s+de\s+(\d{1,2})\s*"
                r"(?:hab(?:itacion(?:es)?|\.)?|dorm(?:itorio(?:s)?|\.)?)\b",
                combined_norm,
            )
            if apt_match:
                count = int(apt_match.group(1))
                if 1 <= count <= 15:
                    max_roommates = count
            if max_roommates is None:
                # Count other room links on the detail page + current room if available
                other_room_links = {
                    str(a.get("href") or "").split("?")[0]
                    for a in soup.select("a[href*='-room-'], a[href*='habitacion-en-alquiler']")
                    if a.get("href")
                }
                if len(other_room_links) >= 2:
                    max_roommates = min(15, len(other_room_links))

    return base_listing.model_copy(
        update={
            "description": full_description[:2000],
            "size_sqm": size_sqm,
            "has_private_bathroom": has_private_bathroom,
            "has_terrace": has_terrace,
            "has_elevator": has_elevator,
            "is_furnished": is_furnished,
            "max_roommates": max_roommates,
        }
    )


class MadridEasyConnector(BaseConnector):
    """Direct JSON search + detail enrichment connector for MadridEasy rooms and apartments."""

    name = "madrideasy"

    def __init__(
        self,
        search_url: str = MADRIDEASY_SEARCH_API_URL,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        fetch_details: bool = True,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
    ) -> None:
        self.search_url = search_url
        self.timeout = timeout
        self.max_pages = max(1, int(max_pages))
        self.fetch_details = fetch_details
        self.max_detail_fetches = max(0, int(max_detail_fetches))

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if not any(s.enabled for s in searches):
            return []

        json_headers = {
            "User-Agent": settings.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
            "X-Requested-With": "XMLHttpRequest",
        }
        html_headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        }

        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                by_id: dict[str, RawListing] = {}
                for page in range(1, self.max_pages + 1):
                    params = {
                        "output": "json",
                        "type[]": "AP,RM",
                        "page": str(page),
                    }
                    resp = client.get(self.search_url, params=params, headers=json_headers)
                    if not resp.is_success:
                        logger.warning(
                            "MadridEasyConnector search returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    page_listings, has_next = parse_madrideasy_search_response(resp.json())
                    if not page_listings:
                        break

                    for item in page_listings:
                        by_id.setdefault(item.external_id, item)

                    if not has_next:
                        break

                if not by_id:
                    return []

                if not self.fetch_details or self.max_detail_fetches <= 0:
                    listings = list(by_id.values())
                    logger.info(
                        "MadridEasyConnector fetched %d listings (search cards only).",
                        len(listings),
                    )
                    return listings

                enriched: list[RawListing] = []
                detail_attempts = 0
                for item in by_id.values():
                    if (
                        detail_attempts < self.max_detail_fetches
                        and item.url
                        and not item.url.endswith("/search")
                    ):
                        detail_attempts += 1
                        try:
                            det_resp = client.get(item.url, headers=html_headers)
                            if det_resp.is_success:
                                enriched.append(
                                    parse_madrideasy_detail_html(det_resp.text, item)
                                )
                                continue
                        except httpx.HTTPError as exc:
                            logger.debug(
                                "MadridEasyConnector detail fetch failed for %s: %s",
                                item.external_id,
                                exc,
                            )
                    enriched.append(item)

                logger.info(
                    "MadridEasyConnector fetched %d listings (%d detail requests).",
                    len(enriched),
                    detail_attempts,
                )
                return enriched
        except httpx.HTTPError as exc:
            logger.warning("MadridEasyConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in MadridEasyConnector: %s", exc)
            return []

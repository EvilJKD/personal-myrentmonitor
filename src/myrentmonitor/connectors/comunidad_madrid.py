"""Direct HTML + Drupal node JSON connector for Comunidad de Madrid Vivienda Virtual."""

from __future__ import annotations

import logging
import math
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
    infer_zone_and_municipality,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

COMUNIDAD_MADRID_BASE_URL = "https://www.comunidad.madrid"
COMUNIDAD_MADRID_SEARCH_URL = (
    "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios"
)
COMUNIDAD_MADRID_NODE_URL_TEMPLATE = "https://www.comunidad.madrid/info/node/{nid}"

_DEFAULT_TIMEOUT = 25.0
_DEFAULT_MAX_PAGES = 15
_DEFAULT_MAX_DETAIL_FETCHES = 80

_NID_RE = re.compile(r"/(?:info/node|vivienda)/(\d+)\b")
_TOTAL_COUNT_RE = re.compile(r"\bde\s+(\d+)\b", re.IGNORECASE)
_SQM_CM_RE = re.compile(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:\u33a1|m(?:²|2\b))", re.IGNORECASE)

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _cm_headers(settings: Settings, accept: str) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": accept,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": COMUNIDAD_MADRID_SEARCH_URL,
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


def _extract_sqm_cm(text: str) -> float | None:
    """Extract surface area supporting Unicode `㎡` (`\\u33a1`), `m²`, and `m2`."""
    if not text:
        return None
    match = _SQM_CM_RE.search(text)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    return value if value > 0 else None


def _extract_nid_from_href(href: str) -> str | None:
    if not href:
        return None
    match = _NID_RE.search(href)
    return match.group(1) if match else None


def _base_nid(external_id: str) -> str:
    return external_id.split("_", 1)[0]


def _classify_cm_type(
    place_type: str,
    text: str,
    rooms: int | None = None,
) -> tuple[PropertyTypeLiteral, bool]:
    """Classify Comunidad de Madrid accommodation type and shared status."""
    pt_clean = strip_accents(place_type or "")
    if any(tok in pt_clean for tok in ("habitacion", "familia", "compartid")):
        return "room", True

    combined = strip_accents(text or "")
    if re.search(r"\b(?:estudio|studio|loft)\b", combined):
        return "studio", False

    if rooms is not None:
        if rooms == 0:
            return "studio", False
        if rooms == 1:
            return "1br", False
        if rooms == 2:
            return "2br", False
        return "other", False

    return "other", False


def _drupal_first_value(payload: dict[str, Any], field: str) -> Any:
    items = payload.get(field)
    if isinstance(items, list) and items and isinstance(items[0], dict):
        return items[0].get("value")
    return None


def _drupal_all_values(payload: dict[str, Any], field: str) -> list[str]:
    items = payload.get(field)
    if not isinstance(items, list):
        return []
    values: list[str] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        raw = entry.get("value")
        if raw is None or isinstance(raw, (bool, dict, list)):
            continue
        cleaned = str(raw).strip()
        if cleaned and cleaned not in values:
            values.append(cleaned)
    return values


def _clean_text(el: Any) -> str:
    if el is None:
        return ""
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def parse_comunidad_madrid_search_html(
    html: str,
    nid_counts: dict[str, int] | None = None,
) -> tuple[list[RawListing], bool, int | None]:
    """Parse one Vivienda Virtual HTML search page into `(listings, has_next, total_count)`."""
    if not html:
        return [], False, None

    soup = BeautifulSoup(html, "html.parser")

    total_count: int | None = None
    summary_el = soup.select_one(".view-header .summary-result")
    if summary_el is not None:
        total_match = _TOTAL_COUNT_RE.search(_clean_text(summary_el))
        if total_match:
            total_count = int(total_match.group(1))

    has_next = soup.select_one("li.pager__item--next a[href], a[rel='next']") is not None

    cards = soup.select(".view-rent-home .views-row")
    if not cards:
        cards = soup.select(".views-row")

    counts = nid_counts if nid_counts is not None else {}
    listings: list[RawListing] = []

    for card in cards:
        link_el = card.select_one("a[href]")
        href = str(link_el.get("href") or "").strip() if link_el else ""
        nid = _extract_nid_from_href(href)
        if not nid:
            continue

        price_el = card.select_one("p.price span.money") or card.select_one("p.price")
        price = extract_price(_clean_text(price_el))
        if price is None or price <= 0:
            continue

        place_type = _clean_text(card.select_one("span.place-to-stay-type"))
        address = _clean_text(card.select_one("h3.place-to-stay-address"))
        zone_label = _clean_text(card.select_one("b"))

        location_hint = " ".join(part for part in (zone_label, address) if part)
        zone, municipality = infer_zone_and_municipality(
            location_hint, fallback_zone="Madrid"
        )

        meta_el = card.select_one("p.description")
        meta_text = _clean_text(meta_el)
        sqm_el = card.select_one("span.square-meters")
        size_sqm = _extract_sqm_cm(_clean_text(sqm_el) or meta_text)

        has_elevator: bool | None = None
        if card.select_one("span.no-elevator") is not None or re.search(
            r"\bsin\s+ascensor\b", strip_accents(meta_text)
        ):
            has_elevator = False
        elif re.search(r"\b(?:con\s+)?ascensor\b", strip_accents(meta_text)):
            has_elevator = True

        desc_snippet = _clean_text(card.select_one("div.description"))
        image_urls = extract_image_urls_from_html_element(
            card, base_url=COMUNIDAD_MADRID_BASE_URL, limit=8
        )

        property_type, is_shared = _classify_cm_type(
            place_type, f"{address} {desc_snippet}"
        )

        counts[nid] = counts.get(nid, 0) + 1
        external_id = nid if counts[nid] == 1 else f"{nid}_{counts[nid]}"

        if place_type and address:
            title = f"{place_type} - {address}"
        elif address:
            title = address
        elif place_type:
            title = f"{place_type} en {zone}"
        else:
            title = f"Alojamiento en {zone}"

        desc_parts: list[str] = []
        if place_type:
            desc_parts.append(f"{place_type}.")
        if zone_label:
            desc_parts.append(f"Zona: {zone_label}.")
        if desc_snippet:
            desc_parts.append(desc_snippet)
        description = " ".join(desc_parts).strip()

        attrs = extract_rental_attributes(title, description, property_type)
        is_furnished: bool | None = None
        if re.search(r"\b(?:amueblad[oa]|mobiliario)\b", strip_accents(description)):
            is_furnished = True

        listings.append(
            RawListing(
                external_id=external_id,
                source="comunidad_madrid",
                url=COMUNIDAD_MADRID_NODE_URL_TEMPLATE.format(nid=nid),
                title=title[:500],
                description=description[:2000],
                property_type=property_type,
                zone=zone,
                municipality=municipality,
                address=address[:500] if address else None,
                price=round(price, 2),
                size_sqm=size_sqm,
                rooms=1 if is_shared else None,
                has_elevator=has_elevator,
                is_furnished=is_furnished,
                image_urls=image_urls,
                is_shared=is_shared,
                max_roommates=attrs["max_roommates"],  # type: ignore[arg-type]
                has_private_bathroom=(
                    True if not is_shared else attrs["has_private_bathroom"]  # type: ignore[arg-type]
                ),
                has_terrace=attrs["has_terrace"],  # type: ignore[arg-type]
            )
        )

    return listings, has_next, total_count


def enrich_comunidad_madrid_listing_from_node_json(
    listing: RawListing,
    payload: Any,
) -> RawListing:
    """Enrich a `RawListing` using `/info/node/<nid>?_format=json` without losing card images."""
    if not isinstance(payload, dict):
        return listing

    latitude = listing.latitude
    longitude = listing.longitude
    loc_list = payload.get("field_location")
    if isinstance(loc_list, list) and loc_list and isinstance(loc_list[0], dict):
        lat = _as_finite_float(loc_list[0].get("lat"))
        lon = _as_finite_float(loc_list[0].get("lon"))
        if lat is not None and -90.0 <= lat <= 90.0:
            latitude = lat
        if lon is not None and -180.0 <= lon <= 180.0:
            longitude = lon

    house_rooms = _as_int(_drupal_first_value(payload, "field_rooms_numbre"))
    if house_rooms is not None and house_rooms < 0:
        house_rooms = None

    house_sqm = _as_finite_float(
        _drupal_first_value(payload, "field_house_square_meter")
    )
    if house_sqm is not None and house_sqm <= 0:
        house_sqm = None

    has_elevator = listing.has_elevator
    elev_val = _drupal_first_value(payload, "field_elevator")
    if isinstance(elev_val, bool):
        has_elevator = elev_val

    notes_raw = _drupal_first_value(payload, "field_notes")
    notes = re.sub(r"\s+", " ", str(notes_raw)).strip() if isinstance(notes_raw, str) else ""

    bills = _drupal_all_values(payload, "field_bills")
    subway = _drupal_all_values(payload, "field_subway")
    train = _drupal_all_values(payload, "field_train")
    bus = _drupal_all_values(payload, "field_bus")

    equip: list[str] = []
    for field, label in (
        ("field_air_conditioner", "aire acondicionado"),
        ("field_pool", "piscina"),
        ("field_garage", "garaje"),
        ("field_storage", "trastero"),
        ("field_pets", "admite mascotas"),
        ("field_adapted_house", "vivienda adaptada"),
    ):
        if _drupal_first_value(payload, field) is True:
            equip.append(label)

    address = listing.address
    if not address:
        geo_addr = _drupal_first_value(
            payload, "field_place_to_stay_address"
        ) or _drupal_first_value(payload, "field_address")
        if isinstance(geo_addr, str) and geo_addr.strip():
            address = geo_addr.strip()[:500]

    canonical_url = listing.url
    path_list = payload.get("path")
    if isinstance(path_list, list) and path_list and isinstance(path_list[0], dict):
        alias = str(path_list[0].get("alias") or "").strip()
        if alias:
            clean_alias = alias.lstrip("/")
            if not clean_alias.startswith("info/"):
                clean_alias = f"info/{clean_alias}"
            canonical_url = urljoin(COMUNIDAD_MADRID_BASE_URL, f"/{clean_alias}")

    is_shared = bool(listing.is_shared)
    if is_shared:
        property_type: PropertyTypeLiteral = "room"
        rooms = 1
        size_sqm = listing.size_sqm
        max_roommates = (
            house_rooms
            if house_rooms is not None and 2 <= house_rooms <= 15
            else listing.max_roommates
        )
    else:
        rooms = house_rooms if house_rooms is not None else listing.rooms
        property_type, _ = _classify_cm_type(
            "", f"{listing.title} {notes}", rooms=rooms
        )
        size_sqm = listing.size_sqm if listing.size_sqm is not None else house_sqm
        max_roommates = listing.max_roommates

    desc_parts: list[str] = []
    if notes:
        desc_parts.append(notes)
    elif listing.description:
        desc_parts.append(listing.description)

    if bills:
        desc_parts.append("Gastos incluidos: " + ", ".join(bills) + ".")

    transit_parts: list[str] = []
    if subway:
        transit_parts.append("Metro cercano: " + ", ".join(subway))
    if train:
        transit_parts.append("Cercanías: " + ", ".join(train))
    if bus:
        transit_parts.append("Bus: " + ", ".join(bus))
    if transit_parts:
        desc_parts.append(" / ".join(transit_parts) + ".")

    if equip:
        desc_parts.append("Equipamiento: " + ", ".join(equip) + ".")

    full_description = " ".join(desc_parts).strip()

    attrs = extract_rental_attributes(listing.title, full_description, property_type)
    has_private_bathroom = listing.has_private_bathroom
    if is_shared and attrs["has_private_bathroom"] is not None:
        has_private_bathroom = bool(attrs["has_private_bathroom"])

    has_terrace = listing.has_terrace
    if attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])

    if is_shared and max_roommates is None and attrs["max_roommates"] is not None:
        max_roommates = int(attrs["max_roommates"])

    is_furnished = listing.is_furnished
    if re.search(
        r"\b(?:amueblad[oa]|mobiliario|equipad[oa])\b",
        strip_accents(full_description),
    ):
        is_furnished = True

    return listing.model_copy(
        update={
            "url": canonical_url,
            "address": address,
            "latitude": latitude,
            "longitude": longitude,
            "property_type": property_type,
            "rooms": rooms,
            "size_sqm": size_sqm,
            "has_elevator": has_elevator,
            "is_furnished": is_furnished,
            "max_roommates": max_roommates,
            "has_private_bathroom": has_private_bathroom,
            "has_terrace": has_terrace,
            "description": full_description[:2000],
            # Preserve card image_urls; field_images[*].url is /info/file/<fid>, not a direct image.
            "image_urls": list(listing.image_urls),
        }
    )


def _zone_matches(listing: RawListing, zones: list[str]) -> bool:
    if not zones:
        return True
    haystack = strip_accents(
        f"{listing.zone} {listing.municipality} {listing.address or ''} {listing.title}"
    )
    return any(strip_accents(z) in haystack for z in zones if z.strip())


def _pre_filter_matches(listing: RawListing, profile: SearchProfile) -> bool:
    """Cheap search-card pre-filter prior to node JSON enrichment."""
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

    if not _zone_matches(listing, profile.zones):
        return False

    if profile.elevator_only and listing.has_elevator is False:
        return False

    if profile.property_types:
        entire_types = {"studio", "1br", "2br", "other"}
        if listing.is_shared:
            if "room" not in profile.property_types:
                return False
        else:
            # Non-shared cards ("Pisos") default to "other" until field_rooms_numbre resolves 1br/2br.
            wants_entire = any(pt in entire_types for pt in profile.property_types)
            if not wants_entire:
                return False

    return True


def _matches_profile(listing: RawListing, profile: SearchProfile) -> bool:
    """Final post-enrichment filter against a `SearchProfile`."""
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

    if profile.min_sqm is not None and (
        listing.size_sqm is None or listing.size_sqm < profile.min_sqm
    ):
        return False

    if not _zone_matches(listing, profile.zones):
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


class ComunidadMadridConnector(BaseConnector):
    """Connector for Comunidad de Madrid 'Vivienda Virtual' student housing board."""

    name = "comunidad_madrid"

    def __init__(
        self,
        search_url: str = COMUNIDAD_MADRID_SEARCH_URL,
        node_url_template: str = COMUNIDAD_MADRID_NODE_URL_TEMPLATE,
        timeout: float = _DEFAULT_TIMEOUT,
        max_pages: int = _DEFAULT_MAX_PAGES,
        fetch_details: bool = True,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
    ) -> None:
        self.search_url = search_url
        self.node_url_template = node_url_template
        self.timeout = timeout
        self.max_pages = max(1, int(max_pages))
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
        html_headers = _cm_headers(
            settings,
            "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        )
        json_headers = _cm_headers(settings, "application/json, text/plain, */*")

        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                raw_cards: list[RawListing] = []
                nid_counts: dict[str, int] = {}

                for page in range(self.max_pages):
                    resp = client.get(
                        self.search_url,
                        params={"page": str(page)},
                        headers=html_headers,
                    )
                    if not resp.is_success:
                        logger.warning(
                            "ComunidadMadridConnector search returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    page_listings, has_next, _ = parse_comunidad_madrid_search_html(
                        resp.text, nid_counts=nid_counts
                    )
                    if not page_listings:
                        break

                    raw_cards.extend(page_listings)
                    if not has_next:
                        break

                if not raw_cards:
                    return []

                if enabled_profiles:
                    candidates = [
                        item
                        for item in raw_cards
                        if any(_pre_filter_matches(item, prof) for prof in enabled_profiles)
                    ]
                else:
                    candidates = raw_cards

                if not candidates:
                    return []

                enriched: list[RawListing] = []
                if self.fetch_details and self.max_detail_fetches > 0:
                    node_cache: dict[str, dict[str, Any] | None] = {}
                    fetches_done = 0

                    for item in candidates:
                        nid = _base_nid(item.external_id)
                        if nid not in node_cache and fetches_done < self.max_detail_fetches:
                            fetches_done += 1
                            node_url = self.node_url_template.format(nid=nid)
                            try:
                                det_resp = client.get(
                                    node_url,
                                    params={"_format": "json"},
                                    headers=json_headers,
                                )
                                if det_resp.is_success:
                                    payload = det_resp.json()
                                    node_cache[nid] = (
                                        payload if isinstance(payload, dict) else None
                                    )
                                else:
                                    node_cache[nid] = None
                            except (httpx.HTTPError, ValueError) as exc:
                                logger.debug(
                                    "ComunidadMadridConnector node JSON failed for %s: %s",
                                    nid,
                                    exc,
                                )
                                node_cache[nid] = None

                        cached_payload = node_cache.get(nid)
                        if cached_payload is not None:
                            enriched.append(
                                enrich_comunidad_madrid_listing_from_node_json(
                                    item, cached_payload
                                )
                            )
                        else:
                            enriched.append(item)
                else:
                    enriched = candidates

                if enabled_profiles:
                    results = [
                        item
                        for item in enriched
                        if any(_matches_profile(item, prof) for prof in enabled_profiles)
                    ]
                else:
                    results = enriched

                logger.info(
                    "ComunidadMadridConnector fetched %d listings (%d pre-filtered from %d cards).",
                    len(results),
                    len(candidates),
                    len(raw_cards),
                )
                return results
        except httpx.HTTPError as exc:
            logger.warning("ComunidadMadridConnector HTTP error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in ComunidadMadridConnector: %s", exc)
            return []

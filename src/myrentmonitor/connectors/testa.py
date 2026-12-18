"""WordPress REST API radar connector for Testa Homes residential promotions in Madrid."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    MADRID_CAPITAL_DISTRICTS,
    MADRID_SURROUNDING_MUNICIPALITIES,
    BaseConnector,
    extract_image_urls_from_payload,
    extract_price,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

TESTA_BASE_URL = "https://www.testahomes.com"
TESTA_PROMOS_API_URL = "https://www.testahomes.com/wp-json/wp/v2/promo"

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_PAGES = 10
_DEFAULT_PER_PAGE = 100
_MAX_MONTHLY_RENT_EUR = 10000.0

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_MADRID_LOCALIZACION_IDS = {20, 25}
_MADRID_CLASS_TOKENS = {"localizaciones-madrid", "localizaciones-madrid-capital"}

_EXTRA_MADRID_MUNICIPALITIES: dict[str, str] = {
    "colmenar viejo": "Colmenar Viejo",
    "paracuellos de jarama": "Paracuellos de Jarama",
    "valdemoro": "Valdemoro",
    "aranjuez": "Aranjuez",
    "torrelodones": "Torrelodones",
    "arganda del rey": "Arganda del Rey",
    "navalcarnero": "Navalcarnero",
    "villalbilla": "Villalbilla",
    "daganzo de arriba": "Daganzo de Arriba",
}

_MADRID_BARRIO_ALIASES: dict[str, tuple[str, str]] = {
    "valdebebas": ("Hortaleza", "Madrid"),
    "sanchinarro": ("Hortaleza", "Madrid"),
    "las tablas": ("Fuencarral-El Pardo", "Madrid"),
    "montecarmelo": ("Fuencarral-El Pardo", "Madrid"),
    "ensanche de vallecas": ("Puente de Vallecas", "Madrid"),
    "villa de vallecas": ("Puente de Vallecas", "Madrid"),
    "pau de carabanchel": ("Carabanchel", "Madrid"),
}

_ROOMS_RE = re.compile(
    r"\b(\d+)\s*(?:dormitorios?|habitaciones?)\b",
    re.IGNORECASE,
)
_BATHROOMS_RE = re.compile(r"\b(\d+)\s*ba[nñ]os?\b", re.IGNORECASE)
_ELEVATOR_NEGATIVE_RE = re.compile(
    r"\b(?:sin|no\s+(?:tiene|dispone\s+de))\s+ascensor(?:es)?\b"
)
_ELEVATOR_POSITIVE_RE = re.compile(r"\bascensor(?:es)?\b")
_TERRACE_NEGATIVE_RE = re.compile(
    r"\b(?:sin|no\s+(?:tiene|dispone\s+de))\s+(?:terrazas?|balcon(?:es)?)\b"
)
_TERRACE_POSITIVE_RE = re.compile(r"\b(?:terrazas?|balcon(?:es)?)\b")
_FURNISHED_NEGATIVE_RE = re.compile(
    r"\b(?:sin\s+amueblar|no\s+amueblad[oa]s?|unfurnished)\b"
)
_FURNISHED_POSITIVE_RE = re.compile(r"\b(?:amueblad[oa]s?|furnished)\b")
_NUMBER_TOKEN_RE = re.compile(r"-?\d+(?:[.,]\d+)*")
_CURRENCY_PRICE_AFTER_RE = re.compile(
    r"(-?\d{1,3}(?:[.,]\d{3})+|-?\d+(?:[.,]\d{1,2})?)\s*(?:€|eur(?:os)?\b)",
    re.IGNORECASE,
)
_CURRENCY_PRICE_BEFORE_RE = re.compile(
    r"(?:€|eur)\s*(-?\d{1,3}(?:[.,]\d{3})+|-?\d+(?:[.,]\d{1,2})?)",
    re.IGNORECASE,
)


def _testa_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{TESTA_BASE_URL}/",
    }


def _clean_html_text(raw: Any) -> str:
    if raw is None or isinstance(raw, (bool, dict, list)):
        return ""
    text = BeautifulSoup(str(raw), "html.parser").get_text(" ", strip=True)
    text = re.sub(r"m\s+2\b", "m2", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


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


def _parse_spanish_price(value: Any) -> float | None:
    """Parse Spanish/numeric price strings such as `'1.250'`, `'1.250,50'`, `'-500'`, or `'1250 €'`."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) and num > 0 else None
    if not isinstance(value, str):
        return None

    cleaned = value.strip()
    if not cleaned:
        return None

    match = _NUMBER_TOKEN_RE.search(cleaned)
    if not match:
        return None

    token = match.group(0)
    sign = -1.0 if token.startswith("-") else 1.0
    unsigned = token.lstrip("-")
    if not unsigned:
        return None

    if "." in unsigned and "," in unsigned:
        if unsigned.rfind(",") > unsigned.rfind("."):
            normalized = unsigned.replace(".", "").replace(",", ".")
        else:
            normalized = unsigned.replace(",", "")
    elif "." in unsigned:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", unsigned):
            normalized = unsigned.replace(".", "")
        else:
            normalized = unsigned
    elif "," in unsigned:
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", unsigned):
            normalized = unsigned.replace(",", "")
        else:
            normalized = unsigned.replace(",", ".")
    else:
        normalized = unsigned

    try:
        num = sign * float(normalized)
    except ValueError:
        return None
    return num if math.isfinite(num) and num > 0 else None


def _extract_text_price(text: str) -> float | None:
    """Extract a full currency price from text without truncating 6+ digit sale prices."""
    if not text:
        return None
    for pattern in (_CURRENCY_PRICE_AFTER_RE, _CURRENCY_PRICE_BEFORE_RE):
        match = pattern.search(text)
        if match:
            parsed = _parse_spanish_price(match.group(1))
            if parsed is not None:
                return parsed
    return extract_price(text)


def _is_testa_madrid_promo(
    item: dict[str, Any],
    promo_subtitle: str,
) -> bool:
    raw_locs = item.get("localizaciones")
    if isinstance(raw_locs, list):
        for loc_id in raw_locs:
            parsed_id = _as_int(loc_id)
            if parsed_id in _MADRID_LOCALIZACION_IDS:
                return True

    raw_classes = item.get("class_list")
    if isinstance(raw_classes, list):
        for cls in raw_classes:
            if isinstance(cls, str) and cls.strip().lower() in _MADRID_CLASS_TOKENS:
                return True

    if promo_subtitle and "madrid" in strip_accents(promo_subtitle):
        return True

    return False


def _match_location_text(hint: str) -> tuple[str, str] | None:
    cleaned = strip_accents(hint or "")
    if not cleaned:
        return None

    for key, muni in MADRID_SURROUNDING_MUNICIPALITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return muni, muni

    for key, muni in _EXTRA_MADRID_MUNICIPALITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return muni, muni

    for key, resolved in _MADRID_BARRIO_ALIASES.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return resolved

    for key, district in MADRID_CAPITAL_DISTRICTS.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return district, "Madrid"

    return None


def _resolve_testa_zone_and_municipality(
    class_list: Any,
    promo_localidad: str,
    promo_subtitle: str,
    promo_address: str,
) -> tuple[str, str]:
    structured_tokens: list[str] = []
    if isinstance(class_list, list):
        for cls in class_list:
            if not isinstance(cls, str):
                continue
            cls_lower = cls.strip().lower()
            if not cls_lower.startswith("localizaciones-"):
                continue
            slug = cls_lower[len("localizaciones-") :].replace("-", " ").strip()
            if strip_accents(slug) not in ("", "madrid", "madrid capital"):
                structured_tokens.append(slug)

    for part in (promo_localidad, promo_subtitle):
        if part:
            structured_tokens.append(part)

    # Prioritize structured taxonomy/subtitle fields before free-form street addresses
    # so streets like "Calle de Pinto, Arganzuela" never hijack municipality to Pinto.
    for token in structured_tokens:
        matched = _match_location_text(token)
        if matched is not None:
            return matched

    if promo_address:
        # Check trailing comma-separated segments (city/district) before full street text.
        segments = [seg.strip() for seg in promo_address.split(",") if seg.strip()]
        for seg in reversed(segments):
            matched = _match_location_text(seg)
            if matched is not None:
                return matched
        matched = _match_location_text(promo_address)
        if matched is not None:
            return matched

    combined_hint = " ".join([*structured_tokens, promo_address]).strip()
    return infer_zone_and_municipality(combined_hint, fallback_zone="Madrid")


def _extract_calidades_dict(acf: dict[str, Any]) -> dict[str, Any]:
    raw_calidades = acf.get("promo_calidades_new")
    if isinstance(raw_calidades, dict):
        return raw_calidades
    if isinstance(raw_calidades, list):
        for entry in raw_calidades:
            if isinstance(entry, dict):
                return entry
    fallback = acf.get("calidades")
    return fallback if isinstance(fallback, dict) else {}


def _extract_yoast_images(item: dict[str, Any], acf: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    yoast = item.get("yoast_head_json")
    if isinstance(yoast, dict):
        og_images = yoast.get("og_image")
        if isinstance(og_images, list):
            for entry in og_images:
                if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                    candidates.append(entry["url"])
    if candidates:
        return normalize_image_urls(candidates, base_url=TESTA_BASE_URL, limit=8)
    return extract_image_urls_from_payload(acf, base_url=TESTA_BASE_URL, limit=8)


def parse_testa_promo_item(item: Any) -> RawListing | None:
    """Parse one Testa Homes WordPress `promo` JSON object into a `RawListing`."""
    if not isinstance(item, dict):
        return None

    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    acf_raw = item.get("acf")
    acf: dict[str, Any] = acf_raw if isinstance(acf_raw, dict) else {}

    promo_subtitle = _clean_html_text(acf.get("promo_subtitle"))
    if not _is_testa_madrid_promo(item, promo_subtitle):
        return None

    if acf.get("promo_disponible") is not True:
        return None

    raw_title_obj = item.get("title")
    title_rendered = (
        _clean_html_text(raw_title_obj.get("rendered"))
        if isinstance(raw_title_obj, dict)
        else _clean_html_text(raw_title_obj)
    )
    raw_content_obj = item.get("content")
    content_text = (
        _clean_html_text(raw_content_obj.get("rendered"))
        if isinstance(raw_content_obj, dict)
        else _clean_html_text(raw_content_obj)
    )
    raw_excerpt_obj = item.get("excerpt")
    excerpt_text = (
        _clean_html_text(raw_excerpt_obj.get("rendered"))
        if isinstance(raw_excerpt_obj, dict)
        else _clean_html_text(raw_excerpt_obj)
    )

    promo_title = _clean_html_text(acf.get("promo_title"))
    promo_edificio = _clean_html_text(acf.get("promo_edificio"))
    promo_localidad = _clean_html_text(acf.get("promo_localidad"))

    price = _parse_spanish_price(acf.get("promo_precio"))
    if price is None:
        price = _extract_text_price(f"{content_text} {excerpt_text} {promo_edificio}")
    if price is None or not math.isfinite(price) or price <= 0 or price > _MAX_MONTHLY_RENT_EUR:
        return None

    promo_loc_raw = acf.get("promo_localizacion")
    promo_loc: dict[str, Any] = promo_loc_raw if isinstance(promo_loc_raw, dict) else {}
    promo_address = _clean_html_text(promo_loc.get("address"))

    latitude = _as_finite_float(promo_loc.get("lat"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    longitude = _as_finite_float(promo_loc.get("lng"))
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    zone, municipality = _resolve_testa_zone_and_municipality(
        class_list=item.get("class_list"),
        promo_localidad=promo_localidad,
        promo_subtitle=promo_subtitle,
        promo_address=promo_address,
    )

    combined_text = " ".join(
        part
        for part in (title_rendered, promo_title, content_text, excerpt_text, promo_edificio)
        if part
    )

    size_sqm = extract_sqm(f"{content_text} {excerpt_text} {promo_edificio}")
    if size_sqm is not None and (not math.isfinite(size_sqm) or size_sqm <= 0):
        size_sqm = None

    rooms_match = _ROOMS_RE.search(combined_text)
    rooms = int(rooms_match.group(1)) if rooms_match else None
    if rooms is None:
        rooms = _as_int(acf.get("promo_dormitorios") or acf.get("promo_habitaciones"))
    if rooms is not None and rooms < 0:
        rooms = None

    baths_match = _BATHROOMS_RE.search(combined_text)
    bathrooms = int(baths_match.group(1)) if baths_match else None
    if bathrooms is None:
        bathrooms = _as_int(acf.get("promo_banos"))
    if bathrooms is not None and bathrooms < 0:
        bathrooms = None

    property_type = normalize_property_type(
        f"{title_rendered} {content_text} {promo_edificio}",
        rooms=rooms,
    )

    if title_rendered and promo_title and strip_accents(promo_title) != strip_accents(title_rendered):
        title = f"{title_rendered} · {promo_title}"
    else:
        title = title_rendered or promo_title or f"Promoción Testa #{external_id}"

    calidades = _extract_calidades_dict(acf)

    cal_features: list[str] = []
    for key, label in (
        ("calidades_ascensor", "ascensor"),
        ("calidades_garaje", "garaje"),
        ("calidades_trastero", "trastero"),
        ("calidades_piscina", "piscina"),
        ("calidades_terraza", "terraza"),
        ("calidades_aire_acondicionado", "aire acondicionado"),
        ("calidades_conserje", "conserjería"),
        ("calidades_zonas_verdes", "zonas verdes"),
    ):
        if calidades.get(key) is True:
            cal_features.append(label)

    desc_parts: list[str] = []
    if promo_subtitle:
        desc_parts.append(promo_subtitle + ".")
    if promo_edificio:
        desc_parts.append(promo_edificio)
    if excerpt_text and excerpt_text not in promo_edificio:
        desc_parts.append(excerpt_text)
    if content_text and content_text not in excerpt_text and content_text not in promo_edificio:
        desc_parts.append(content_text)
    if cal_features:
        desc_parts.append("Calidades: " + ", ".join(cal_features) + ".")
    description = re.sub(r"\s+", " ", " ".join(desc_parts)).strip()

    norm_desc = strip_accents(f"{title} {description}")

    raw_furnished = acf.get("promo_amueblada")
    if isinstance(raw_furnished, bool):
        is_furnished: bool | None = raw_furnished
    elif _FURNISHED_NEGATIVE_RE.search(norm_desc):
        is_furnished = False
    elif _FURNISHED_POSITIVE_RE.search(norm_desc):
        is_furnished = True
    else:
        is_furnished = None

    raw_elevator = calidades.get("calidades_ascensor")
    if isinstance(raw_elevator, bool):
        has_elevator: bool | None = raw_elevator
    elif _ELEVATOR_NEGATIVE_RE.search(norm_desc):
        has_elevator = False
    elif _ELEVATOR_POSITIVE_RE.search(norm_desc):
        has_elevator = True
    else:
        has_elevator = None

    attrs = extract_rental_attributes(title, description, property_type)
    if calidades.get("calidades_terraza") is True:
        has_terrace: bool | None = True
    elif _TERRACE_NEGATIVE_RE.search(norm_desc):
        has_terrace = False
    elif attrs["has_terrace"] is not None:
        has_terrace = bool(attrs["has_terrace"])
    elif _TERRACE_POSITIVE_RE.search(norm_desc):
        has_terrace = True
    else:
        has_terrace = None

    url = str(item.get("link") or "").strip() or f"{TESTA_BASE_URL}/promociones/"
    address = (promo_address or promo_localidad or promo_subtitle or None)
    if address:
        address = address[:500]

    fingerprint = hashlib.sha256(f"testa:{external_id}".encode("utf-8")).hexdigest()[:32]

    try:
        return RawListing(
            external_id=external_id,
            source="testa",
            url=url[:1024],
            title=title[:500],
            description=description[:2000],
            property_type=property_type,
            zone=zone,
            municipality=municipality,
            address=address,
            latitude=latitude,
            longitude=longitude,
            price=round(price, 2),
            size_sqm=size_sqm,
            rooms=rooms,
            bathrooms=bathrooms,
            has_elevator=has_elevator,
            is_furnished=is_furnished,
            image_urls=_extract_yoast_images(item, acf),
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=bool(has_terrace) if has_terrace is not None else None,
            fingerprint=fingerprint,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        logger.debug("Skipping malformed Testa promo %s: %s", external_id, exc)
        return None


def parse_testa_response(payload: Any) -> list[RawListing]:
    """Parse `/wp-json/wp/v2/promo` JSON list into normalized `RawListing` objects."""
    if not isinstance(payload, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for item in payload:
        listing = parse_testa_promo_item(item)
        if listing is None or listing.external_id in seen_ids:
            continue
        seen_ids.add(listing.external_id)
        listings.append(listing)
    return listings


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


class TestaHomesConnector(BaseConnector):
    """WordPress REST API radar connector for Testa Homes promotions in Madrid."""

    name = "testa"

    def __init__(
        self,
        promos_url: str = TESTA_PROMOS_API_URL,
        max_pages: int = _DEFAULT_MAX_PAGES,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.promos_url = promos_url
        self.max_pages = max(1, int(max_pages))
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _testa_headers(settings)
        collected: list[RawListing] = []
        seen_ids: set[str] = set()

        try:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                headers=headers,
            ) as client:
                wp_total_pages: int | None = None
                for page in range(1, self.max_pages + 1):
                    resp = client.get(
                        self.promos_url,
                        params={"per_page": _DEFAULT_PER_PAGE, "page": page},
                    )
                    if not resp.is_success:
                        logger.warning(
                            "TestaHomesConnector returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    if wp_total_pages is None:
                        raw_tp = resp.headers.get("X-WP-TotalPages")
                        parsed_tp = _as_int(raw_tp)
                        if parsed_tp is not None and parsed_tp >= 1:
                            wp_total_pages = min(parsed_tp, self.max_pages)

                    payload = resp.json()
                    if not isinstance(payload, list) or not payload:
                        break

                    for listing in parse_testa_response(payload):
                        if listing.external_id not in seen_ids:
                            seen_ids.add(listing.external_id)
                            collected.append(listing)

                    if wp_total_pages is not None:
                        if page >= wp_total_pages:
                            break
                    elif len(payload) < _DEFAULT_PER_PAGE:
                        break
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("TestaHomesConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in TestaHomesConnector: %s", exc)
            return []

        if enabled_profiles:
            results = [
                listing
                for listing in collected
                if any(_matches_profile(listing, prof) for prof in enabled_profiles)
            ]
        else:
            results = collected

        logger.info(
            "TestaHomesConnector fetched %d listings (%d active Madrid promos).",
            len(results),
            len(collected),
        )
        return results

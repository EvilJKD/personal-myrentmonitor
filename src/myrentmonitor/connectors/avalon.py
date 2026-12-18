"""JSON catalog + detail HTML connector for Avalon (vivetuavalon.com) rentals in Madrid."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pydantic import ValidationError

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    MADRID_SURROUNDING_MUNICIPALITIES,
    BaseConnector,
    extract_price,
    extract_rental_attributes,
    extract_sqm,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

AVALON_BASE_URL = "https://www.vivetuavalon.com"
AVALON_PROMOTIONS_API_URL = "https://www.vivetuavalon.com/promotions/"

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_DETAIL_FETCHES = 30

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_AVALON_MUNI_ALIASES: tuple[tuple[str, tuple[str, str]], ...] = (
    ("madrid (valdebebas)", ("Hortaleza", "Madrid")),
    ("valdebebas", ("Hortaleza", "Madrid")),
    ("arganda del rey", ("Arganda del Rey", "Arganda del Rey")),
    ("villalbilla", ("Villalbilla", "Villalbilla")),
    ("colmenar viejo", ("Colmenar Viejo", "Colmenar Viejo")),
    ("torrelodones", ("Torrelodones", "Torrelodones")),
    ("aranjuez", ("Aranjuez", "Aranjuez")),
    ("navalcarnero", ("Navalcarnero", "Navalcarnero")),
    ("daganzo de arriba", ("Daganzo de Arriba", "Daganzo de Arriba")),
)

_FEATURE_TRANSLATIONS: dict[str, str] = {
    "elevator": "ascensor",
    "ascensor": "ascensor",
    "pool": "piscina",
    "swimming_pool": "piscina",
    "piscina": "piscina",
    "gym": "gimnasio",
    "gimnasio": "gimnasio",
    "garage": "garaje",
    "parking": "garaje",
    "garaje": "garaje",
    "concierge": "conserjería",
    "doorman": "conserjería",
    "conserjeria": "conserjería",
    "garden": "jardín",
    "jardin": "jardín",
    "terrace": "terraza",
    "terraza": "terraza",
    "storage": "trastero",
    "storage_room": "trastero",
    "trastero": "trastero",
    "paddle": "pista de pádel",
    "padel": "pista de pádel",
    "playground": "zona infantil",
    "children_area": "zona infantil",
    "coworking": "coworking",
    "solarium": "solárium",
    "air_conditioning": "aire acondicionado",
    "aire acondicionado": "aire acondicionado",
    "pets": "admite mascotas",
    "pet_friendly": "admite mascotas",
    "security": "vigilancia",
}

_AVALON_DOC_PREFIXES = (
    "promotion_promotionpage__",
    "planvive_municipality__",
)
_M2_SPACE_RE = re.compile(r"m\s+2\b", re.IGNORECASE)
_ROOMS_CODE_RE = re.compile(r"^\s*(\d+)\s*(?:d|dorm(?:itorios?)?|hab(?:itaciones?)?|br)?\s*$", re.IGNORECASE)


def _normalize_avalon_source(src: dict[str, Any]) -> dict[str, Any]:
    """Flatten Wagtail/Elasticsearch prefixed `_source` fields into canonical keys."""
    if not isinstance(src, dict):
        return {}

    stripped: dict[str, Any] = {}
    for key, val in src.items():
        if not isinstance(key, str):
            continue
        clean_key = key
        for prefix in _AVALON_DOC_PREFIXES:
            if key.startswith(prefix):
                clean_key = key[len(prefix) :]
                break
        if clean_key == key:
            stripped[clean_key] = val
        else:
            stripped.setdefault(clean_key, val)

    alias_map: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("state", ("promotion_state_filter", "state")),
        ("city", ("promotion_city_filter", "city")),
        ("muni", ("promotion_municipality_filter", "promotion_municipality", "muni", "municipality")),
        ("address", ("promotion_address_complete_filter", "address", "street")),
        ("location", ("coordenates_filter", "coordinates_filter", "location")),
        ("url", ("url_promotion_filter", "url", "promo_url", "slug")),
        ("typologies", ("typology_availability_and_rooms_filter", "typologies")),
        ("carousel", ("images_carousel_filter", "carousel", "images", "gallery")),
        ("rental_type", ("rental_type_filter", "rental_type")),
        ("is_plan_vive", ("is_plan_vive_filter", "is_plan_vive")),
        (
            "min_price_available",
            (
                "min_price_available",
                "min_price_available_filter",
                "minimum_price_filter",
                "min_price",
                "price",
            ),
        ),
    )

    for canonical, candidates in alias_map:
        if stripped.get(canonical) is not None and stripped.get(canonical) != "":
            continue
        for cand in candidates:
            val = stripped.get(cand)
            if val is not None and val != "":
                stripped[canonical] = val
                break

    return stripped


def _avalon_headers(settings: Settings, *, accept: str) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": accept,
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{AVALON_BASE_URL}/",
    }


def _unit_fingerprint(source: str, external_id: str) -> str:
    return hashlib.sha256(f"{source}:{external_id}".encode("utf-8")).hexdigest()[:32]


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


def _extract_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return re.sub(r"\s+", " ", value).strip()
    if isinstance(value, dict):
        for key in ("name", "title", "label", "value", "text"):
            v = value.get(key)
            if isinstance(v, str) and v.strip():
                return re.sub(r"\s+", " ", v).strip()
        return ""
    if isinstance(value, list):
        parts = [_extract_text(v) for v in value]
        return " ".join(p for p in parts if p)
    return str(value).strip()


def _extract_token_list(value: Any) -> list[str]:
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if isinstance(value, dict):
        txt = _extract_text(value)
        return [txt] if txt else []
    if isinstance(value, list):
        tokens: list[str] = []
        for entry in value:
            txt = _extract_text(entry)
            if txt:
                tokens.append(txt)
        return tokens
    return []


def _parse_avalon_price(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return round(num, 2) if math.isfinite(num) and num > 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        parsed = extract_price(raw)
        if parsed is not None and math.isfinite(parsed) and parsed > 0:
            return round(parsed, 2)
        if "." in raw and "," in raw:
            normalized = raw.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,2}\.\d{3}", raw):
            normalized = raw.replace(".", "")
        else:
            normalized = raw.replace(",", ".")
        normalized = re.sub(r"[^\d.]", "", normalized)
        if not normalized:
            return None
        try:
            num = float(normalized)
            return round(num, 2) if math.isfinite(num) and num > 0 else None
        except ValueError:
            return None
    return None


def _is_madrid_promotion(src: dict[str, Any]) -> bool:
    norm_src = _normalize_avalon_source(src)
    state_text = _extract_text(norm_src.get("state"))
    if state_text:
        state_norm = strip_accents(state_text)
        return state_norm in ("madrid", "comunidad de madrid")

    city_text = _extract_text(norm_src.get("city"))
    muni_text = _extract_text(norm_src.get("muni") or norm_src.get("municipality"))
    city_muni_norm = strip_accents(f"{city_text} {muni_text}")
    if not city_muni_norm:
        return False

    if "alovera" in city_muni_norm or "guadalajara" in city_muni_norm:
        return False
    if "madrid" in city_muni_norm:
        return True
    for alias, _ in _AVALON_MUNI_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", city_muni_norm):
            return True
    for key in MADRID_SURROUNDING_MUNICIPALITIES:
        if re.search(rf"\b{re.escape(key)}\b", city_muni_norm):
            return True
    return False


def _resolve_avalon_zone_and_municipality(
    city: str,
    muni: str,
    address: str,
    title: str,
) -> tuple[str, str]:
    combined = strip_accents(" ".join(p for p in (city, muni, address, title) if p))
    for alias, target in _AVALON_MUNI_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", combined):
            return target

    hint = " ".join(p for p in (city, muni, address) if p)
    return infer_zone_and_municipality(hint, fallback_zone="Madrid")


def _classify_avalon_typology(
    rooms_value: Any,
    fallback_title: str,
) -> tuple[PropertyTypeLiteral, int | None]:
    raw_str = _extract_text(rooms_value)
    norm = strip_accents(raw_str)

    if norm in ("studio", "estudio", "loft") or "estudio" in norm or "studio" in norm:
        return "studio", 0

    match = _ROOMS_CODE_RE.match(norm)
    if match:
        count = int(match.group(1))
        if count == 0:
            return "studio", 0
        if count == 1:
            return "1br", 1
        if count == 2:
            return "2br", 2
        if count > 2:
            return "other", count

    numeric = _as_int(rooms_value)
    if numeric is not None and numeric >= 0:
        if numeric == 0:
            return "studio", 0
        if numeric == 1:
            return "1br", 1
        if numeric == 2:
            return "2br", 2
        return "other", numeric

    inferred = normalize_property_type(fallback_title)
    if inferred == "room":
        inferred = "other"
    return inferred, None


def _extract_avalon_coords(src: dict[str, Any]) -> tuple[float | None, float | None]:
    lat_raw = src.get("lat") if src.get("lat") is not None else src.get("latitude")
    lon_raw = (
        src.get("lng")
        if src.get("lng") is not None
        else src.get("lon")
        if src.get("lon") is not None
        else src.get("longitude")
    )

    loc = src.get("location")
    if isinstance(loc, dict):
        if lat_raw is None:
            lat_raw = loc.get("lat") if loc.get("lat") is not None else loc.get("latitude")
        if lon_raw is None:
            lon_raw = (
                loc.get("lng")
                if loc.get("lng") is not None
                else loc.get("lon")
                if loc.get("lon") is not None
                else loc.get("longitude")
            )

    lat = _as_finite_float(lat_raw)
    lon = _as_finite_float(lon_raw)
    if lat is not None and not (-90.0 <= lat <= 90.0):
        lat = None
    if lon is not None and not (-180.0 <= lon <= 180.0):
        lon = None
    return lat, lon


def _extract_avalon_images(
    src: dict[str, Any],
    typology_sf_id: str | None = None,
) -> list[str]:
    prioritized: list[str] = []
    other_carousel: list[str] = []

    def _entry_url(entry: Any) -> str | None:
        if isinstance(entry, str):
            return entry.strip() or None
        if isinstance(entry, dict):
            for key in ("url", "src", "image", "image_url", "full_url"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
                if isinstance(val, dict):
                    nested = _entry_url(val)
                    if nested:
                        return nested
        return None

    for field in ("carousel", "images", "gallery"):
        raw_list = src.get(field)
        if not isinstance(raw_list, list):
            continue
        for entry in raw_list:
            img_url = _entry_url(entry)
            if not img_url:
                continue
            entry_sf_id = ""
            if isinstance(entry, dict):
                entry_sf_id = str(
                    entry.get("sf_id")
                    or entry.get("typology_id")
                    or ""
                ).strip()
            if typology_sf_id and (
                entry_sf_id == typology_sf_id or typology_sf_id in img_url
            ):
                prioritized.append(img_url)
            else:
                other_carousel.append(img_url)

    image_filter = src.get("image_filter")
    filter_url = _entry_url(image_filter)
    candidates = prioritized + other_carousel
    if filter_url:
        candidates.append(filter_url)

    return normalize_image_urls(candidates, base_url=AVALON_BASE_URL, limit=8)


def _translate_features(features: list[str]) -> list[str]:
    translated: list[str] = []
    seen: set[str] = set()
    for feat in features:
        norm = strip_accents(feat).replace("-", "_").replace(" ", "_")
        label = _FEATURE_TRANSLATIONS.get(norm)
        if label is None:
            norm_space = strip_accents(feat)
            label = _FEATURE_TRANSLATIONS.get(norm_space) or feat.strip().lower()
        if label and label not in seen:
            seen.add(label)
            translated.append(label)
    return translated


def _format_typology_label(rooms_raw: Any, property_type: PropertyTypeLiteral, rooms: int | None) -> str:
    txt = _extract_text(rooms_raw)
    if property_type == "studio":
        return "Estudio"
    if rooms == 1:
        return "1 dormitorio"
    if rooms is not None and rooms >= 2:
        return f"{rooms} dormitorios"
    return txt or "Vivienda"


def _parse_avalon_promotion_with_meta(
    item: dict[str, Any],
) -> list[tuple[RawListing, bool]]:
    """Parse one Avalon `_source` or ES doc into `[(RawListing, has_detail_url)]`."""
    if not isinstance(item, dict):
        return []

    doc_id = str(item.get("_id") or "").strip()
    if isinstance(item.get("_source"), dict):
        raw_src = item["_source"]
    else:
        raw_src = item

    if not isinstance(raw_src, dict):
        return []

    src = _normalize_avalon_source(raw_src)
    if not _is_madrid_promotion(src):
        return []

    raw_pk = src.get("pk") if src.get("pk") is not None else src.get("id")
    pk = str(raw_pk).strip() if raw_pk is not None and not isinstance(raw_pk, (bool, dict, list)) else ""
    if not pk and "__" in doc_id:
        pk = doc_id.split("__", 1)[1].strip()
    if not pk:
        pk = str(src.get("slug") or doc_id or "").strip()
    if not pk:
        return []

    content_types = src.get("content_type")
    ct_norm = (
        " ".join(strip_accents(str(ct)) for ct in content_types)
        if isinstance(content_types, list)
        else strip_accents(str(content_types or ""))
    )
    rental_type = _extract_text(src.get("rental_type"))
    is_planvive = (
        doc_id.startswith("planvive_municipality__")
        or any(
            isinstance(k, str) and k.startswith("planvive_municipality__")
            for k in raw_src
        )
        or "planvive.municipality" in ct_norm
        or src.get("is_plan_vive") is True
        or "plan vive" in strip_accents(rental_type)
    )

    raw_typologies = src.get("typologies")
    typologies = (
        [t for t in raw_typologies if isinstance(t, dict)]
        if isinstance(raw_typologies, list)
        else []
    )
    avail_typs = [t for t in typologies if (_as_int(t.get("availability")) or 0) > 0]
    promo_avail_flag = src.get("is_promotion_available_filter") is True

    if not promo_avail_flag and not avail_typs:
        return []

    city = _extract_text(src.get("city"))
    muni = _extract_text(src.get("muni") or src.get("municipality"))
    address = _extract_text(src.get("address") or src.get("street"))
    promo_title = _extract_text(
        src.get("title")
        or src.get("name")
        or src.get("promotion_name")
        or src.get("municipality_name")
    )
    if not promo_title:
        promo_title = muni or city or f"Promoción Avalon #{pk}"
    if is_planvive and "plan vive" not in strip_accents(promo_title):
        promo_title = f"Plan Vive {promo_title}"

    raw_promo_url = _extract_text(
        src.get("url") or src.get("promo_url") or src.get("slug")
    )
    if raw_promo_url:
        if not raw_promo_url.startswith(("http://", "https://", "/")):
            raw_promo_url = f"/{raw_promo_url}"
        promo_url = urljoin(AVALON_BASE_URL, raw_promo_url)
        has_promo_detail_url = promo_url.rstrip("/") != AVALON_PROMOTIONS_API_URL.rstrip("/")
    else:
        promo_url = AVALON_PROMOTIONS_API_URL
        has_promo_detail_url = False

    zone, municipality = _resolve_avalon_zone_and_municipality(
        city=city,
        muni=muni,
        address=address,
        title=promo_title,
    )
    latitude, longitude = _extract_avalon_coords(src)

    housing_types = _extract_token_list(src.get("housing_type_filter"))
    housing_norm = strip_accents(" ".join(housing_types))
    raw_features = _extract_token_list(src.get("promotion_features_filter"))
    features_es = _translate_features(raw_features)
    features_norm = strip_accents(" ".join(raw_features + features_es))

    has_elevator: bool | None = None
    if "sin ascensor" in features_norm:
        has_elevator = False
    elif "elevator" in features_norm or "ascensor" in features_norm:
        has_elevator = True

    if not rental_type and is_planvive:
        rental_type = "Plan Vive"

    discount_msg = _extract_text(
        src.get("discount_message")
        or src.get("discount")
        or src.get("discounts")
        or src.get("offer_message")
        or src.get("promo_message")
    )

    promo_price = _parse_avalon_price(
        src.get("min_price_available")
        if src.get("min_price_available") is not None
        else src.get("minimum_price_filter")
        if src.get("minimum_price_filter") is not None
        else src.get("min_price")
        if src.get("min_price") is not None
        else src.get("price")
    )

    results: list[tuple[RawListing, bool]] = []
    seen_ids: set[str] = set()

    if avail_typs:
        for idx, typ in enumerate(avail_typs):
            sf_id = str(typ.get("sf_id") or "").strip()
            rooms_raw = typ.get("rooms")
            rooms_tag = str(rooms_raw).strip() if rooms_raw is not None else ""
            if sf_id:
                external_id = f"{pk}_{sf_id}"
            elif rooms_tag:
                external_id = f"{pk}_{rooms_tag}"
            else:
                external_id = f"{pk}_{idx}"

            if external_id in seen_ids:
                if sf_id:
                    continue
                external_id = f"{external_id}_{idx}"

            price = _parse_avalon_price(
                typ.get("min_price_available")
                if typ.get("min_price_available") is not None
                else typ.get("minimum_price_filter")
                if typ.get("minimum_price_filter") is not None
                else typ.get("min_price")
                if typ.get("min_price") is not None
                else typ.get("price")
            )
            if price is None:
                price = promo_price
            if price is None or price <= 0:
                continue

            raw_typ_url = typ.get("url")
            has_typ_detail_url = isinstance(raw_typ_url, str) and bool(raw_typ_url.strip())
            listing_url = (
                urljoin(AVALON_BASE_URL, raw_typ_url.strip())
                if has_typ_detail_url
                else promo_url
            )

            property_type, rooms = _classify_avalon_typology(
                rooms_raw,
                fallback_title=f"{promo_title} {_extract_text(typ.get('title') or typ.get('name'))}",
            )
            typ_label = _format_typology_label(rooms_raw, property_type, rooms)
            title = (
                f"{promo_title} · {typ_label}"
                if strip_accents(typ_label) not in strip_accents(promo_title)
                else promo_title
            )

            sqm_candidate = (
                typ.get("size_sqm")
                or typ.get("sqm")
                or typ.get("area")
                or typ.get("surface")
                or typ.get("superficie")
            )
            size_sqm = _as_finite_float(sqm_candidate)
            if size_sqm is not None and size_sqm <= 0:
                size_sqm = None

            avail_units = _as_int(typ.get("availability"))
            desc_parts: list[str] = []
            if address:
                desc_parts.append(f"Dirección: {address}.")
            if avail_units is not None and avail_units > 0:
                noun = "vivienda disponible" if avail_units == 1 else "viviendas disponibles"
                desc_parts.append(f"{avail_units} {noun}.")
            if rental_type:
                desc_parts.append(f"Régimen: {rental_type}.")
            if features_es:
                desc_parts.append("Equipamiento: " + ", ".join(features_es) + ".")
            if discount_msg:
                desc_parts.append(discount_msg)
            description = " ".join(desc_parts).strip()

            attrs = extract_rental_attributes(title, description, property_type)
            has_terrace: bool | None = (
                True
                if "atico" in housing_norm
                else bool(attrs["has_terrace"])
                if attrs["has_terrace"] is not None
                else None
            )

            images = _extract_avalon_images(src, typology_sf_id=sf_id or None)

            try:
                listing = RawListing(
                    external_id=external_id,
                    source="avalon",
                    url=listing_url,
                    title=title[:500],
                    description=description[:2000],
                    property_type=property_type,
                    zone=zone,
                    municipality=municipality,
                    address=address[:500] if address else None,
                    latitude=latitude,
                    longitude=longitude,
                    price=price,
                    size_sqm=size_sqm,
                    rooms=rooms,
                    has_elevator=has_elevator,
                    is_furnished=None,
                    image_urls=images,
                    is_shared=False,
                    max_roommates=None,
                    has_private_bathroom=True,
                    has_terrace=has_terrace,
                    fingerprint=_unit_fingerprint("avalon", external_id),
                )
            except (ValidationError, ValueError, TypeError) as exc:
                logger.debug("Skipping malformed Avalon typology %s: %s", external_id, exc)
                continue

            seen_ids.add(external_id)
            results.append((listing, has_typ_detail_url))

        return results

    # Fallback: promotion-level listing when no typology has explicit availability > 0
    if promo_price is None or promo_price <= 0:
        return []

    external_id = pk
    property_type, rooms = _classify_avalon_typology(None, fallback_title=promo_title)

    desc_parts = []
    if address:
        desc_parts.append(f"Dirección: {address}.")
    if rental_type:
        desc_parts.append(f"Régimen: {rental_type}.")
    if features_es:
        desc_parts.append("Equipamiento: " + ", ".join(features_es) + ".")
    if discount_msg:
        desc_parts.append(discount_msg)
    description = " ".join(desc_parts).strip()

    attrs = extract_rental_attributes(promo_title, description, property_type)
    has_terrace = (
        True
        if "atico" in housing_norm
        else bool(attrs["has_terrace"])
        if attrs["has_terrace"] is not None
        else None
    )
    images = _extract_avalon_images(src)

    try:
        listing = RawListing(
            external_id=external_id,
            source="avalon",
            url=promo_url,
            title=promo_title[:500],
            description=description[:2000],
            property_type=property_type,
            zone=zone,
            municipality=municipality,
            address=address[:500] if address else None,
            latitude=latitude,
            longitude=longitude,
            price=promo_price,
            rooms=rooms,
            has_elevator=has_elevator,
            is_furnished=None,
            image_urls=images,
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=has_terrace,
            fingerprint=_unit_fingerprint("avalon", external_id),
        )
    except (ValidationError, ValueError, TypeError) as exc:
        logger.debug("Skipping malformed Avalon promotion %s: %s", external_id, exc)
        return []

    return [(listing, has_promo_detail_url)]


def parse_avalon_promotion(item: dict[str, Any]) -> list[RawListing]:
    """Parse one Avalon ES promotion document (`_source` or `{_id, _source}`) into `RawListing`s."""
    return [listing for listing, _ in _parse_avalon_promotion_with_meta(item)]


def parse_avalon_response(payload: Any) -> list[RawListing]:
    """Parse `GET /promotions/` JSON payload into Madrid `RawListing` objects."""
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        for listing in parse_avalon_promotion(item):
            if listing.external_id in seen_ids:
                continue
            seen_ids.add(listing.external_id)
            listings.append(listing)
    return listings


def enrich_avalon_listing_from_detail_html(
    html: str,
    base_listing: RawListing,
) -> RawListing:
    """Enrich an Avalon `RawListing` from a typology detail page HTML."""
    if not html or not html.strip():
        return base_listing

    soup = BeautifulSoup(html, "html.parser")

    scroll_blocks = soup.select(".c-typology__scroll")
    if scroll_blocks:
        parts: list[str] = []
        for block in scroll_blocks:
            for acc in block.select(".c-accordion"):
                acc.decompose()
            txt = re.sub(r"\s+", " ", block.get_text(" ", strip=True)).strip()
            if txt:
                parts.append(txt)
        scoped_raw = " ".join(parts)
    else:
        for acc in soup.select(".c-accordion, script, style, noscript"):
            acc.decompose()
        main = soup.select_one("main") or soup.body or soup
        scoped_raw = re.sub(r"\s+", " ", main.get_text(" ", strip=True)).strip()

    scoped_text = _M2_SPACE_RE.sub("m2", scoped_raw)

    # Also build full page text without .c-accordion for building-level elevator/furnished hints
    for acc in soup.select(".c-accordion, script, style, noscript"):
        acc.decompose()
    page_raw = re.sub(
        r"\s+",
        " ",
        (soup.select_one("main") or soup.body or soup).get_text(" ", strip=True),
    ).strip()
    page_text = _M2_SPACE_RE.sub("m2", page_raw)

    extracted_price = extract_price(scoped_text)
    price = (
        round(extracted_price, 2)
        if extracted_price is not None and math.isfinite(extracted_price) and extracted_price > 0
        else base_listing.price
    )

    extracted_sqm = extract_sqm(scoped_text)
    size_sqm = (
        extracted_sqm
        if extracted_sqm is not None and math.isfinite(extracted_sqm) and extracted_sqm > 0
        else base_listing.size_sqm
    )

    norm_page = strip_accents(page_text)
    has_elevator = base_listing.has_elevator
    if re.search(r"\bsin\s+ascensor(?:es)?\b", norm_page):
        has_elevator = False
    elif re.search(r"\b(?:ascensor(?:es)?|elevators?)\b", norm_page):
        has_elevator = True

    is_furnished = base_listing.is_furnished
    if re.search(r"\b(?:sin\s+amueblar|no\s+amueblad[oa]s?|unfurnished)\b", norm_page):
        is_furnished = False
    elif re.search(r"\b(?:amueblad[oa]s?|furnished)\b", norm_page):
        is_furnished = True

    norm_scoped = strip_accents(scoped_text)
    attrs = extract_rental_attributes(
        base_listing.title, scoped_text, base_listing.property_type
    )
    has_terrace = base_listing.has_terrace
    if has_terrace is None:
        if re.search(
            r"\bsin\s+(?:terrazas?|balcon(?:es)?)\b|\bno\s+tiene\s+(?:terrazas?|balcon(?:es)?)\b|\bno\s+(?:terrace|balcony)\b",
            norm_scoped,
        ):
            has_terrace = False
        elif re.search(
            r"\b(?:terrazas?|balcon(?:es)?|patios?|aticos?|terraces?|balcon(?:y|ies)|solarium)\b",
            norm_scoped,
        ):
            has_terrace = True
        elif attrs["has_terrace"] is not None:
            has_terrace = bool(attrs["has_terrace"])

    desc_parts: list[str] = []
    if base_listing.description:
        desc_parts.append(base_listing.description)
    if scoped_text and scoped_text not in (base_listing.description or ""):
        desc_parts.append(scoped_text[:600])
    full_description = " ".join(desc_parts).strip()[:2000]

    return base_listing.model_copy(
        update={
            "price": price,
            "size_sqm": size_sqm,
            "has_elevator": has_elevator,
            "is_furnished": is_furnished,
            "has_terrace": has_terrace,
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


class AvalonConnector(BaseConnector):
    """JSON promotions + detail HTML connector for Avalon (vivetuavalon.com)."""

    name = "avalon"

    def __init__(
        self,
        promotions_url: str = AVALON_PROMOTIONS_API_URL,
        fetch_details: bool = True,
        max_detail_fetches: int = _DEFAULT_MAX_DETAIL_FETCHES,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.promotions_url = promotions_url
        self.fetch_details = fetch_details
        self.max_detail_fetches = max(0, int(max_detail_fetches))
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        json_headers = _avalon_headers(settings, accept="application/json")
        html_headers = _avalon_headers(
            settings,
            accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        )

        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                resp = client.get(self.promotions_url, headers=json_headers)
                if not resp.is_success:
                    logger.warning(
                        "AvalonConnector promotions returned HTTP %d.",
                        resp.status_code,
                    )
                    return []
                payload = resp.json()

                if not isinstance(payload, dict) or not isinstance(
                    payload.get("data"), list
                ):
                    return []

                parsed_pairs: list[tuple[RawListing, bool]] = []
                seen_ids: set[str] = set()
                for item in payload["data"]:
                    for listing, has_detail_url in _parse_avalon_promotion_with_meta(item):
                        if listing.external_id in seen_ids:
                            continue
                        seen_ids.add(listing.external_id)
                        parsed_pairs.append((listing, has_detail_url))

                if not parsed_pairs:
                    return []

                enriched: list[RawListing] = []
                if self.fetch_details and self.max_detail_fetches > 0:
                    html_cache: dict[str, str | None] = {}
                    fetches_done = 0

                    for listing, has_detail_url in parsed_pairs:
                        if has_detail_url and listing.url:
                            if (
                                listing.url not in html_cache
                                and fetches_done < self.max_detail_fetches
                            ):
                                fetches_done += 1
                                try:
                                    det_resp = client.get(
                                        listing.url, headers=html_headers
                                    )
                                    html_cache[listing.url] = (
                                        det_resp.text if det_resp.is_success else None
                                    )
                                except (httpx.HTTPError, ValueError) as exc:
                                    logger.debug(
                                        "AvalonConnector detail fetch failed for %s: %s",
                                        listing.url,
                                        exc,
                                    )
                                    html_cache[listing.url] = None

                            cached_html = html_cache.get(listing.url)
                            if cached_html:
                                enriched.append(
                                    enrich_avalon_listing_from_detail_html(
                                        cached_html, listing
                                    )
                                )
                                continue

                        enriched.append(listing)
                else:
                    enriched = [listing for listing, _ in parsed_pairs]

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
                    "AvalonConnector fetched %d/%d Madrid listings.",
                    len(results),
                    len(enriched),
                )
                return results
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("AvalonConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in AvalonConnector: %s", exc)
            return []

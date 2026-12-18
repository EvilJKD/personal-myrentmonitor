"""Next.js Algolia proxy radar connector for Nestar Homes rental flats in Madrid."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from datetime import date
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import ValidationError

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    MADRID_SURROUNDING_MUNICIPALITIES,
    BaseConnector,
    infer_zone_and_municipality,
    normalize_image_urls,
    normalize_property_type,
    strip_accents,
)
from myrentmonitor.models import RawListing

logger = logging.getLogger(__name__)

NESTAR_BASE_URL = "https://www.nestarhomes.es"
NESTAR_FLATS_API_URL = "https://www.nestarhomes.es/api/flats"
_NESTAR_FALLBACK_LISTING_URL = "https://www.nestarhomes.es/alquiler-pisos/viviendas"

_DEFAULT_TIMEOUT = 20.0
_DEFAULT_MAX_PAGES = 20
_DEFAULT_HITS_PER_PAGE = 100
_MAX_MONTHLY_RENT_EUR = 10000.0

_ALLOWED_VENTA_ALQUILER = {"ALQUILER", "ALQ_VENT"}
_UNAVAILABLE_STATUS_TOKENS = ("reservada", "ocupacion", "escrituracion")

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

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

_FLOOR_UA_RE = re.compile(r"\bP(\d{1,2})\b", re.IGNORECASE)
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_NUMBER_TOKEN_RE = re.compile(r"-?\d+(?:[.,]\d+)*")


def _nestar_headers(settings: Settings) -> dict[str, str]:
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{NESTAR_BASE_URL}/alquiler-pisos/viviendas",
    }


def build_nestar_search_payload(
    page: int = 0,
    hits_per_page: int = _DEFAULT_HITS_PER_PAGE,
) -> dict[str, str]:
    """Build the JSON payload for `POST https://www.nestarhomes.es/api/flats`."""
    params = urlencode(
        {
            "hitsPerPage": max(1, int(hits_per_page)),
            "page": max(0, int(page)),
            "filters": (
                "tipoDeUsoDescription:Vivienda "
                "AND ventaAlquiler:ALQUILER "
                "AND importeRecibofinal > 0"
            ),
        }
    )
    return {"params": params}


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


def _parse_spanish_price(value: Any) -> float | None:
    """Parse Spanish/numeric price strings such as `'1.150'`, `'1.150,50'`, or `'1.150 €'`."""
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


def _extract_tipo_zona_info(hit: dict[str, Any]) -> str:
    tipo_zona = hit.get("tipoZona")
    if isinstance(tipo_zona, dict):
        return str(tipo_zona.get("infoAdicional") or "").strip()
    if isinstance(tipo_zona, str):
        return tipo_zona.strip()
    return ""


def _extract_zona_or_ciudad(hit: dict[str, Any]) -> str:
    tipo_zona_info = _extract_tipo_zona_info(hit)
    ciudad = str(hit.get("ciudad") or "").strip()
    if tipo_zona_info and ciudad:
        if strip_accents(ciudad) in strip_accents(tipo_zona_info):
            return tipo_zona_info
        return f"{tipo_zona_info} {ciudad}"
    return tipo_zona_info or ciudad


def build_nestar_listing_url(hit: dict[str, Any]) -> str:
    """Construct the canonical Nestar Homes listing URL from an Algolia hit dict."""
    if not isinstance(hit, dict):
        return _NESTAR_FALLBACK_LISTING_URL

    codigo = str(hit.get("codigoUnidadAlquiler") or "").strip()
    if not codigo:
        return _NESTAR_FALLBACK_LISTING_URL

    tipo_desc = str(hit.get("tipoDeUsoDescription") or "").strip() or "Vivienda"
    rooms = _as_int(hit.get("habitaciones"))
    zona_or_ciudad = _extract_zona_or_ciudad(hit)

    if rooms is None or rooms <= 0:
        street_or_ue = str(hit.get("STREET") or hit.get("nombreUE") or "").strip()
        desc = f"{tipo_desc} en {street_or_ue} {zona_or_ciudad}"
    else:
        street = str(hit.get("STREET") or "").strip()
        hab_word = "habitaciones" if rooms > 1 else "habitación"
        desc = f"{tipo_desc} de {rooms} {hab_word} en {street} {zona_or_ciudad}"

    slug = _SLUG_NON_ALNUM_RE.sub("-", strip_accents(desc)).strip("-")
    code_slug = re.sub(r"\s+", "-", codigo.replace("/", "-")).strip("-")

    if slug and code_slug:
        return f"{NESTAR_BASE_URL}/vivienda/{slug}-{code_slug}"
    if code_slug:
        return f"{NESTAR_BASE_URL}/vivienda/{code_slug}"
    return _NESTAR_FALLBACK_LISTING_URL


def _normalize_nestar_zone(hit: dict[str, Any]) -> tuple[str, str]:
    ciudad = str(hit.get("ciudad") or "").strip()
    tipo_zona_info = _extract_tipo_zona_info(hit)

    hz = hit.get("hierarchicalZonas")
    lvl2 = ""
    if isinstance(hz, dict):
        raw_lvl2 = hz.get("lvl2") or hz.get("lvl1") or ""
        if isinstance(raw_lvl2, list):
            lvl2 = " ".join(str(x) for x in raw_lvl2 if x)
        elif raw_lvl2 is not None:
            lvl2 = str(raw_lvl2).strip()

    combined = " ".join(part for part in (ciudad, tipo_zona_info, lvl2) if part).strip()
    normalized = strip_accents(combined)
    normalized = re.sub(r"\bcarbanchel\b", "carabanchel", normalized)
    normalized = re.sub(r"\b(?:valdebernardo|(?:el\s+)?canaveral)\b", "vicalvaro", normalized)
    normalized = re.sub(r"\b(?:sanchinarro|valdebebas)\b", "hortaleza", normalized)

    for key, muni in MADRID_SURROUNDING_MUNICIPALITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", normalized):
            return muni, muni

    for key, muni in _EXTRA_MADRID_MUNICIPALITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", normalized):
            return muni, muni

    return infer_zone_and_municipality(normalized, fallback_zone="Madrid")


def _extract_caracteristicas(hit: dict[str, Any]) -> tuple[set[str], set[str]]:
    codes: set[str] = set()
    labels: set[str] = set()
    raw = hit.get("caracteristicas")

    def _collect(entry: Any) -> None:
        if isinstance(entry, str):
            val = entry.strip()
            if val:
                codes.add(val.upper())
                labels.add(strip_accents(val))
        elif isinstance(entry, list):
            for item in entry:
                _collect(item)
        elif isinstance(entry, dict):
            for key in ("codigo", "code", "id", "clave"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    codes.add(val.strip().upper())
            for key in ("descripcion", "description", "nombre", "name", "label"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    labels.add(strip_accents(val))
            for key, val in entry.items():
                if isinstance(val, (dict, list)):
                    key_clean = str(key).strip()
                    if key_clean:
                        codes.add(key_clean.upper())
                        labels.add(strip_accents(key_clean))
                    _collect(val)

    _collect(raw)
    return codes, labels


def _parse_yes_no_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    norm = strip_accents(str(value)).strip()
    if not norm:
        return None
    if re.search(r"\bsi\b", norm) or norm in ("true", "1", "s", "x"):
        return True
    if re.search(r"\bno\b", norm) or norm in ("false", "0", "n"):
        return False
    return None


def _clean_argumentario(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = re.sub(r"\s*##+\s*", ". ", raw.strip())
    cleaned = re.sub(r"\.\s*\.+", ".", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" .")


def parse_nestar_hit(hit: Any) -> RawListing | None:
    """Parse one Nestar Homes Algolia hit dict into a normalized `RawListing`."""
    if not isinstance(hit, dict):
        return None

    venta_alquiler = str(hit.get("ventaAlquiler") or "").strip().upper()
    if venta_alquiler not in _ALLOWED_VENTA_ALQUILER:
        return None

    is_disp_raw = hit.get("isDisponible")
    is_disp_upper: str | None = None
    if is_disp_raw is not None:
        is_disp_upper = str(is_disp_raw).strip().upper()
        if is_disp_upper != "X":
            return None

    estado_code_raw = (
        hit.get("codigoEstadoOcuacion")
        if hit.get("codigoEstadoOcuacion") is not None
        else hit.get("codigoEstadoOcupacion")
    )
    estado_code: str | None = None
    if estado_code_raw is not None and str(estado_code_raw).strip() != "":
        estado_code = str(estado_code_raw).strip()
        if estado_code != "02":
            return None

    estado_desc = str(hit.get("estadoDescripcion") or "").strip()
    estado_desc_norm = strip_accents(estado_desc)
    if any(tok in estado_desc_norm for tok in _UNAVAILABLE_STATUS_TOKENS):
        return None

    cod_prov = str(hit.get("codigoProvincia") or "").strip()
    prov_norm = strip_accents(str(hit.get("provincia") or "")).strip()
    if not (cod_prov == "28" or prov_norm == "madrid"):
        return None

    raw_recibo = hit.get("importeRecibofinal")
    price = _parse_spanish_price(raw_recibo)
    if (
        price is None
        and raw_recibo in (None, "")
        and venta_alquiler == "ALQUILER"
    ):
        price = _parse_spanish_price(hit.get("importeSinBonificacion"))

    if price is None or not math.isfinite(price) or price <= 0 or price > _MAX_MONTHLY_RENT_EUR:
        return None

    external_id = str(
        hit.get("codigoUnidadAlquiler") or hit.get("objectID") or ""
    ).strip()
    if not external_id:
        return None

    rooms = _as_int(hit.get("habitaciones"))
    if rooms is not None and rooms < 0:
        rooms = None

    bathrooms = _as_int(hit.get("banos"))
    if bathrooms is not None and bathrooms < 0:
        bathrooms = None

    tipo_desc = str(hit.get("tipoDeUsoDescription") or "").strip() or "Vivienda"
    nombre_amigable = str(hit.get("nombreAmigableUA") or "").strip()
    nombre_ue = str(hit.get("nombreUE") or "").strip()
    nombre_edificio = str(hit.get("nombreEdificio") or "").strip()
    street = str(hit.get("STREET") or "").strip()
    house_num = str(hit.get("houseNumber1") or "").strip()
    ciudad = str(hit.get("ciudad") or "").strip()

    street_or_ue = street or nombre_ue or ciudad or "Madrid"
    if rooms is not None and rooms > 0:
        hab_word = "habitaciones" if rooms != 1 else "habitación"
        title = f"{tipo_desc} de {rooms} {hab_word} en {street_or_ue}"
    elif rooms == 0:
        title = f"Estudio en {street_or_ue}"
    else:
        base_label = nombre_ue or tipo_desc
        if ciudad and strip_accents(ciudad) not in strip_accents(base_label):
            title = f"{base_label} en {ciudad}"
        else:
            title = base_label

    property_type = normalize_property_type(
        f"{tipo_desc} {nombre_amigable}",
        rooms=rooms,
    )

    size_sqm: float | None = None
    for size_field in ("metrosUtiles", "metrosComputablesUA", "metrosConstruidosUA"):
        candidate_sqm = _as_finite_float(hit.get(size_field))
        if candidate_sqm is not None and math.isfinite(candidate_sqm) and candidate_sqm > 0:
            size_sqm = candidate_sqm
            break

    zone, municipality = _normalize_nestar_zone(hit)

    addr_line = f"{street} {house_num}".strip() if street else nombre_ue
    address = addr_line[:500] if addr_line else None

    floor_match = _FLOOR_UA_RE.search(nombre_amigable)
    floor = str(int(floor_match.group(1))) if floor_match else None

    car_codes, car_labels = _extract_caracteristicas(hit)

    is_furnished = _parse_yes_no_flag(hit.get("hasAmueblado"))
    has_terrace = _parse_yes_no_flag(hit.get("hasTerrazas"))
    if has_terrace is None and (
        "AV08" in car_codes or any("terraza" in lbl for lbl in car_labels)
    ):
        has_terrace = True
    elif has_terrace is False and "AV08" in car_codes:
        has_terrace = True

    has_elevator: bool | None = (
        True
        if ("AZ06" in car_codes or any("ascensor" in lbl for lbl in car_labels))
        else None
    )
    has_garage = (
        _parse_yes_no_flag(hit.get("hasGaraje")) is True
        or _parse_yes_no_flag(hit.get("garaje")) is True
        or any("garaje" in lbl or "parking" in lbl for lbl in car_labels)
    )
    has_pool = (
        _parse_yes_no_flag(hit.get("hasPiscina")) is True
        or _parse_yes_no_flag(hit.get("piscina")) is True
        or any("piscina" in lbl for lbl in car_labels)
    )

    amenities: list[str] = []
    if has_garage:
        amenities.append("garaje")
    if has_pool:
        amenities.append("piscina")
    if has_terrace is True:
        amenities.append("terraza")
    if has_elevator is True:
        amenities.append("ascensor")
    if is_furnished is True:
        amenities.append("amueblado")

    info_gen = hit.get("informacionGeneral")
    arg_raw = info_gen.get("argumentario") if isinstance(info_gen, dict) else None
    argumentario = _clean_argumentario(arg_raw)

    desc_parts: list[str] = []
    if argumentario:
        desc_parts.append(argumentario + ".")
    if nombre_edificio:
        desc_parts.append(f"Edificio: {nombre_edificio}.")
    if estado_desc:
        desc_parts.append(f"Estado: {estado_desc}.")
    if amenities:
        desc_parts.append("Equipamiento: " + ", ".join(amenities) + ".")
    description = re.sub(r"\s+", " ", " ".join(desc_parts)).strip()

    latitude = _as_finite_float(hit.get("latitud"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    longitude = _as_finite_float(hit.get("longitud"))
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    raw_fotos = hit.get("fotos")
    foto_urls = (
        [f["url"] for f in raw_fotos if isinstance(f, dict) and isinstance(f.get("url"), str)]
        if isinstance(raw_fotos, list)
        else []
    )
    image_urls = normalize_image_urls(foto_urls, base_url=NESTAR_BASE_URL, limit=8)

    available_from = (
        date.today() if (estado_code == "02" or is_disp_upper == "X") else None
    )

    fingerprint = hashlib.sha256(f"nestar:{external_id}".encode("utf-8")).hexdigest()[:32]

    try:
        return RawListing(
            external_id=external_id,
            source="nestar",
            url=build_nestar_listing_url(hit)[:1024],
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
            floor=floor,
            has_elevator=has_elevator,
            is_furnished=is_furnished,
            image_urls=image_urls,
            is_shared=False,
            max_roommates=None,
            has_private_bathroom=True,
            has_terrace=has_terrace,
            available_from=available_from,
            fingerprint=fingerprint,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        logger.debug("Skipping malformed Nestar hit %s: %s", external_id, exc)
        return None


def parse_nestar_response(payload: Any) -> list[RawListing]:
    """Parse `/api/flats` JSON response dict into normalized `RawListing` objects."""
    if not isinstance(payload, dict):
        return []

    hits = payload.get("hits")
    if not isinstance(hits, list):
        return []

    listings: list[RawListing] = []
    seen_ids: set[str] = set()
    for hit in hits:
        listing = parse_nestar_hit(hit)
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


class NestarHomesConnector(BaseConnector):
    """Algolia-backed Next.js radar connector for Nestar Homes rental flats in Madrid."""

    name = "nestar"

    def __init__(
        self,
        flats_url: str = NESTAR_FLATS_API_URL,
        max_pages: int = _DEFAULT_MAX_PAGES,
        hits_per_page: int = _DEFAULT_HITS_PER_PAGE,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self.flats_url = flats_url
        self.max_pages = max(1, int(max_pages))
        self.hits_per_page = max(1, int(hits_per_page))
        self.timeout = timeout

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _nestar_headers(settings)
        collected: list[RawListing] = []
        seen_ids: set[str] = set()

        try:
            with httpx.Client(
                timeout=self.timeout,
                follow_redirects=True,
                headers=headers,
            ) as client:
                for page in range(self.max_pages):
                    req_payload = build_nestar_search_payload(
                        page=page,
                        hits_per_page=self.hits_per_page,
                    )
                    resp = client.post(self.flats_url, json=req_payload)
                    if not resp.is_success:
                        logger.warning(
                            "NestarHomesConnector returned HTTP %d on page %d.",
                            resp.status_code,
                            page,
                        )
                        break

                    data = resp.json()
                    if not isinstance(data, dict):
                        break

                    raw_hits = data.get("hits")
                    if not isinstance(raw_hits, list) or not raw_hits:
                        break

                    for listing in parse_nestar_response(data):
                        if listing.external_id not in seen_ids:
                            seen_ids.add(listing.external_id)
                            collected.append(listing)

                    nb_pages = _as_int(data.get("nbPages"))
                    if nb_pages is not None:
                        total_pages = min(max(0, nb_pages), self.max_pages)
                        if page + 1 >= total_pages:
                            break
                    elif len(raw_hits) < self.hits_per_page:
                        break
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("NestarHomesConnector request error: %s", exc)
            return []
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in NestarHomesConnector: %s", exc)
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
            "NestarHomesConnector fetched %d listings (%d active Madrid flats).",
            len(results),
            len(collected),
        )
        return results

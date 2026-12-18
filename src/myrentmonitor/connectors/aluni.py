"""Direct JSON search API connector for Aluni student rooms and studios in Madrid."""

from __future__ import annotations

import logging
import math
import re
from datetime import date, timedelta
from typing import Any

import httpx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import (
    BaseConnector,
    infer_zone_and_municipality,
    normalize_image_urls,
    strip_accents,
)
from myrentmonitor.models import PropertyTypeLiteral, RawListing

logger = logging.getLogger(__name__)

ALUNI_BASE_URL = "https://www.aluni.net"
ALUNI_SEARCH_API_URL = "https://www.aluni.net/es/buscador/crear-consulta"
ALUNI_ROOM_URL_PREFIX = (
    "https://www.aluni.net/es/pisos-estudiantes/alquilar-habitacion"
)
ALUNI_UPLOADS_PREFIX = "https://www.aluni.net/uploads/pisos"

ALUNI_MADRID_CITY: dict[str, Any] = {
    "id": "1",
    "nombre": "Madrid",
    "latitud": 40.43318,
    "longitud": -3.715737,
}
ALUNI_ALCALA_CITY: dict[str, Any] = {
    "id": "6",
    "nombre": "Alcalá de Henares",
    "latitud": 40.480561,
    "longitud": -3.369831,
}
ALUNI_MADRID_REGION_CITIES: tuple[dict[str, Any], ...] = (
    ALUNI_MADRID_CITY,
    ALUNI_ALCALA_CITY,
)

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_ITEMS = 250
_ROOM_NUM_RE = re.compile(r"H(\d+)", re.IGNORECASE)
_LINEA_SUFFIX_RE = re.compile(r"\s*\(L[ií]nea:[^)]*\)", re.IGNORECASE)

_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _aluni_headers(settings: Settings) -> dict[str, str]:
    """Build polite JSON headers expected by Aluni's search endpoint."""
    ua = settings.user_agent
    if "mozilla" not in ua.lower():
        ua = _BROWSER_USER_AGENT
    return {
        "User-Agent": ua,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        "Referer": f"{ALUNI_BASE_URL}/es/buscar/madrid",
    }


def build_aluni_search_payload(
    todas: bool = True,
    reference_date: date | None = None,
    city: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the JSON payload for `POST /es/buscador/crear-consulta`."""
    ref = reference_date or date.today()
    arrival = (ref + timedelta(days=14)).strftime("%d/%m/%Y")
    departure = (ref + timedelta(days=195)).strftime("%d/%m/%Y")
    return {
        "id": "",
        "ciudad": dict(city or ALUNI_MADRID_CITY),
        "sexo": "0",
        "fechaLlegada": arrival,
        "fechaSalida": departure,
        "tipo": "habitaciones",
        "todas": bool(todas),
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


def _as_flag(value: Any) -> bool | None:
    num = _as_int(value)
    if num == 1:
        return True
    if num == 0:
        return False
    return None


def _extract_room_number(room_id: str) -> str | None:
    match = _ROOM_NUM_RE.search(room_id or "")
    return match.group(1) if match else None


def _build_aluni_image_urls(item: dict[str, Any]) -> list[str]:
    """Construct verified Aluni `/uploads/pisos/{pisoId}/H{numHab}/med/{file}` URLs."""
    raw_id = str(item.get("id") or "").strip()
    piso_id = _as_int(item.get("pisoId"))
    room_num = _extract_room_number(raw_id)

    candidates: list[str] = []
    for key in ("fotoPreferida", "fotoPreferidaPlazaDoble"):
        photo = str(item.get(key) or "").strip()
        if not photo:
            continue
        lower = photo.lower()
        if lower.startswith(("http://", "https://", "/")):
            candidates.append(photo)
        elif piso_id is not None and piso_id > 0 and room_num is not None:
            candidates.append(
                f"{ALUNI_UPLOADS_PREFIX}/{piso_id}/H{room_num}/med/{photo}"
            )

    return normalize_image_urls(candidates, base_url=ALUNI_BASE_URL, limit=8)


def _clean_barrio(barrio: str) -> str:
    cleaned = _LINEA_SUFFIX_RE.sub("", barrio or "").strip()
    return re.sub(r"\s+", " ", cleaned).strip(" ,.-")


def _parse_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if len(cleaned) < 10:
        return None
    try:
        return date.fromisoformat(cleaned[:10])
    except ValueError:
        return None


def parse_aluni_item(
    item: dict[str, Any],
    *,
    default_zone: str = "Madrid",
    default_municipality: str = "Madrid",
) -> RawListing | None:
    """Parse one Aluni `habitaciones` JSON dict into a normalized `RawListing`."""
    if not isinstance(item, dict):
        return None

    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, (bool, dict, list)):
        return None
    external_id = str(raw_id).strip()
    if not external_id:
        return None

    price = _as_finite_float(item.get("precio"))
    if price is None or price <= 0:
        return None

    tipo_inmueble = str(item.get("tipoInmueble") or "").strip().lower()
    modalidad = str(item.get("modalidadAlquiler") or "").strip().lower()
    num_habs = _as_int(item.get("numeroHabitaciones"))
    if num_habs is not None and num_habs <= 0:
        num_habs = None

    if (
        tipo_inmueble == "estudio"
        and modalidad != "compartido"
        and (num_habs is None or num_habs <= 1)
    ):
        property_type: PropertyTypeLiteral = "studio"
        is_shared = False
    else:
        property_type = "room"
        is_shared = True

    max_roommates: int | None = None
    if is_shared and num_habs is not None and num_habs >= 2:
        max_roommates = num_habs

    has_private_bathroom = _as_flag(item.get("wc"))
    if has_private_bathroom is None and not is_shared:
        has_private_bathroom = True

    has_terrace = _as_flag(item.get("terraza"))
    has_elevator = _as_flag(item.get("ascensor"))
    available_from = _parse_iso_date(item.get("fechaLibre"))

    raw_barrio = str(item.get("barrio") or "").strip()
    raw_zona = str(item.get("zona") or "").strip()
    codigo_postal = str(item.get("codigoPostal") or "").strip()

    location_hint = " ".join(
        part for part in (raw_barrio, raw_zona, codigo_postal) if part
    )
    if default_municipality != "Madrid":
        zone, municipality = default_zone, default_municipality
    else:
        zone, municipality = infer_zone_and_municipality(
            location_hint, fallback_zone=default_zone
        )

    clean_barrio = _clean_barrio(raw_barrio)
    addr_base = clean_barrio or raw_zona
    if addr_base:
        if codigo_postal and codigo_postal not in addr_base:
            address: str | None = f"{addr_base} ({codigo_postal})"
        else:
            address = addr_base
    elif codigo_postal:
        address = f"Madrid ({codigo_postal})"
    else:
        address = None

    latitude = _as_finite_float(item.get("latitud"))
    longitude = _as_finite_float(item.get("longitud"))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        latitude = None
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        longitude = None

    place_label = clean_barrio or zone or "Madrid"
    if property_type == "studio":
        title = f"Estudio en {place_label}"
    elif modalidad == "familia":
        title = f"Habitación en familia en {place_label}"
    else:
        title = f"Habitación en {place_label}"

    desc_parts: list[str] = []
    if tipo_inmueble and modalidad:
        if num_habs is not None:
            desc_parts.append(
                f"Alojamiento en {tipo_inmueble} ({modalidad}, {num_habs} plazas)."
            )
        else:
            desc_parts.append(f"Alojamiento en {tipo_inmueble} ({modalidad}).")
    elif num_habs is not None:
        desc_parts.append(f"Piso de {num_habs} plazas.")

    if raw_zona:
        desc_parts.append(f"Zona de referencia: {raw_zona}.")

    estancia_min = _as_int(item.get("estanciaMinima"))
    larga_estancia = _as_flag(item.get("largaEstancia"))
    if estancia_min and estancia_min > 0:
        suffix = " (admite larga estancia)" if larga_estancia else ""
        desc_parts.append(f"Estancia mínima: {estancia_min} días{suffix}.")
    elif larga_estancia:
        desc_parts.append("Admite larga estancia.")

    extras: list[str] = []
    if _as_flag(item.get("internet")) is True:
        extras.append("internet")
    if _as_flag(item.get("aireAcondicionado")) is True:
        extras.append("aire acondicionado")
    if has_private_bathroom is True:
        extras.append("baño exclusivo")
    if has_terrace is True:
        extras.append("terraza")
    if has_elevator is True:
        extras.append("ascensor")
    if extras:
        desc_parts.append("Equipamiento: " + ", ".join(extras) + ".")

    rating = _as_finite_float(item.get("valoracionMedia"))
    if rating is not None and rating > 0:
        desc_parts.append(f"Valoración media Aluni: {rating:.1f}/5.")

    nearby = item.get("lugaresCercanos")
    if isinstance(nearby, list):
        transits: list[str] = []
        for entry in nearby:
            if not isinstance(entry, dict):
                continue
            mt = str(entry.get("medioTransporte") or "").strip()
            if mt and mt not in transits:
                transits.append(mt)
            if len(transits) >= 2:
                break
        if transits:
            desc_parts.append("Transporte cercano: " + "; ".join(transits) + ".")

    return RawListing(
        external_id=external_id,
        source="aluni",
        url=f"{ALUNI_ROOM_URL_PREFIX}/{external_id}",
        title=title[:500],
        description=" ".join(desc_parts).strip()[:2000],
        property_type=property_type,
        zone=zone,
        municipality=municipality,
        address=address[:500] if address else None,
        latitude=latitude,
        longitude=longitude,
        price=round(price, 2),
        rooms=1,
        has_elevator=has_elevator,
        is_furnished=True,
        image_urls=_build_aluni_image_urls(item),
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=has_private_bathroom,
        has_terrace=has_terrace,
        available_from=available_from,
    )


def parse_aluni_response(
    payload: Any,
    *,
    default_zone: str = "Madrid",
    default_municipality: str = "Madrid",
) -> tuple[list[tuple[RawListing, int]], int]:
    """Parse `/es/buscador/crear-consulta` JSON into `([(listing, urgencia)], total)`."""
    if not isinstance(payload, dict):
        return [], 0

    raw_total = payload.get("totalHabitaciones")
    total_count = int(raw_total) if isinstance(raw_total, int) and raw_total >= 0 else 0

    raw_items = payload.get("habitaciones")
    if not isinstance(raw_items, list):
        return [], total_count

    results: list[tuple[RawListing, int]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        listing = parse_aluni_item(
            item,
            default_zone=default_zone,
            default_municipality=default_municipality,
        )
        if listing is None or listing.external_id in seen_ids:
            continue
        seen_ids.add(listing.external_id)
        urgencia = _as_int(item.get("urgencia")) if isinstance(item, dict) else 0
        results.append((listing, urgencia or 0))

    return results, total_count


def _matches_profile(listing: RawListing, profile: SearchProfile) -> bool:
    """Return True if `listing` satisfies the filters of `profile`."""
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
    if (
        profile.max_roommates is not None
        and listing.max_roommates is not None
        and listing.max_roommates > profile.max_roommates
    ):
        return False

    return True


class AluniConnector(BaseConnector):
    """Direct JSON search API connector for Aluni student rooms in Madrid and Alcalá de Henares."""

    name = "aluni"

    def __init__(
        self,
        search_url: str = ALUNI_SEARCH_API_URL,
        max_items: int = _DEFAULT_MAX_ITEMS,
        timeout_seconds: float = _DEFAULT_TIMEOUT,
        cities: tuple[dict[str, Any], ...] = ALUNI_MADRID_REGION_CITIES,
    ) -> None:
        self.search_url = search_url
        self.max_items = max(1, int(max_items))
        self.timeout_seconds = timeout_seconds
        self.cities = cities

    def is_configured(self, settings: Settings) -> bool:
        return True

    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        if searches and not any(s.enabled for s in searches):
            return []

        enabled_profiles = [s for s in searches if s.enabled]
        headers = _aluni_headers(settings)
        parsed_by_id: dict[str, tuple[RawListing, int]] = {}

        try:
            with httpx.Client(
                timeout=self.timeout_seconds,
                follow_redirects=True,
                headers=headers,
            ) as client:
                for city in self.cities:
                    payload = build_aluni_search_payload(todas=True, city=city)
                    resp = client.post(self.search_url, json=payload)
                    if not resp.is_success:
                        logger.warning(
                            "AluniConnector search returned HTTP %d for %s.",
                            resp.status_code,
                            city.get("nombre"),
                        )
                        continue
                    data = resp.json()
                    city_name = str(city.get("nombre") or "Madrid")
                    is_alcala = "alcala" in strip_accents(city_name)
                    default_zone = "Alcala de Henares" if is_alcala else "Madrid"
                    default_muni = "Alcala de Henares" if is_alcala else "Madrid"
                    pairs, _ = parse_aluni_response(
                        data,
                        default_zone=default_zone,
                        default_municipality=default_muni,
                    )
                    for listing, urgencia in pairs:
                        parsed_by_id.setdefault(listing.external_id, (listing, urgencia))
        except httpx.HTTPError as exc:
            logger.warning("AluniConnector HTTP error: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning("Unexpected error in AluniConnector: %s", exc)

        parsed_pairs = list(parsed_by_id.values())
        if not parsed_pairs:
            return []
        if enabled_profiles:
            filtered = [
                (listing, urgencia)
                for listing, urgencia in parsed_pairs
                if any(_matches_profile(listing, prof) for prof in enabled_profiles)
            ]
        else:
            filtered = parsed_pairs

        filtered.sort(
            key=lambda pair: (
                pair[0].available_from is None,
                pair[0].available_from or date.max,
                -pair[1],
            )
        )

        listings = [listing for listing, _ in filtered[: self.max_items]]
        logger.info(
            "AluniConnector fetched %d/%d listings (capped at %d).",
            len(listings),
            len(filtered),
            self.max_items,
        )
        return listings

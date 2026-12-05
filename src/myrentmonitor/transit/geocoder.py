"""Geocoding helpers for Madrid addresses and neighborhoods."""

from __future__ import annotations

import logging
import unicodedata

import httpx

logger = logging.getLogger(__name__)

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"

# Bounding box for Comunidad de Madrid: left (west), top (north), right (east), bottom (south)
MADRID_VIEWBOX = "-4.6,41.2,-3.0,39.8"

# Built-in fallback centroid coordinates (lat, lon) for major Madrid districts,
# neighborhoods, and surrounding municipalities. Keys are normalized lowercase ASCII.
MADRID_ZONE_CENTROIDS: dict[str, tuple[float, float]] = {
    # Madrid districts & central neighborhoods
    "centro": (40.4153, -3.7074),
    "sol": (40.4169, -3.7035),
    "malasana": (40.4260, -3.7044),
    "universidad": (40.4260, -3.7044),
    "chueca": (40.4222, -3.6976),
    "justicia": (40.4234, -3.6968),
    "lavapies": (40.4088, -3.7009),
    "embajadores": (40.4055, -3.7024),
    "la latina": (40.4112, -3.7099),
    "palacio": (40.4148, -3.7131),
    "cortes": (40.4155, -3.6976),
    "letras": (40.4145, -3.6990),
    "chamberi": (40.4342, -3.7038),
    "salamanca": (40.4297, -3.6815),
    "retiro": (40.4115, -3.6762),
    "arganzuela": (40.3988, -3.6948),
    "tetuan": (40.4606, -3.6986),
    "chamartin": (40.4621, -3.6766),
    "moncloa": (40.4355, -3.7190),
    "moncloa-aravaca": (40.4355, -3.7190),
    "arguelles": (40.4310, -3.7166),
    "latina": (40.4024, -3.7458),
    "carabanchel": (40.3837, -3.7402),
    "vallecas": (40.3886, -3.6596),
    "puente de vallecas": (40.3935, -3.6620),
    "villa de vallecas": (40.3739, -3.6122),
    "usera": (40.3845, -3.7068),
    "ciudad lineal": (40.4457, -3.6513),
    "hortaleza": (40.4744, -3.6411),
    "fuencarral": (40.4945, -3.7005),
    "fuencarral-el pardo": (40.4945, -3.7005),
    "moratalaz": (40.4074, -3.6494),
    "villaverde": (40.3490, -3.6960),
    "san blas": (40.4289, -3.6152),
    "san blas-canillejas": (40.4289, -3.6152),
    "barajas": (40.4737, -3.5778),
    "vicalvaro": (40.4041, -3.6081),
    # Surrounding municipalities in Comunidad de Madrid
    "getafe": (40.3083, -3.7327),
    "leganes": (40.3272, -3.7635),
    "alcorcon": (40.3458, -3.8249),
    "mostoles": (40.3223, -3.8650),
    "pozuelo de alarcon": (40.4329, -3.8134),
    "pozuelo": (40.4329, -3.8134),
    "majadahonda": (40.4728, -3.8722),
    "alcobendas": (40.5475, -3.6420),
    "san sebastian de los reyes": (40.5562, -3.6263),
    "las rozas": (40.4929, -3.8737),
    "las rozas de madrid": (40.4929, -3.8737),
    "alcala de henares": (40.4818, -3.3643),
    "fuenlabrada": (40.2842, -3.7942),
    "parla": (40.2360, -3.7675),
    "torrejon de ardoz": (40.4554, -3.4697),
    "coslada": (40.4238, -3.5613),
    "rivas-vaciamadrid": (40.3260, -3.5106),
    "boadilla del monte": (40.4050, -3.8784),
    "tres cantos": (40.6009, -3.7081),
    "colmenar viejo": (40.6591, -3.7676),
    "pinto": (40.2415, -3.6999),
    "valdemoro": (40.1908, -3.6789),
    "arganda del rey": (40.3008, -3.4372),
    "madrid": (40.4168, -3.7038),
}


def _normalize_place(value: str | None) -> str:
    """Lowercase, strip accents, and collapse whitespace for lookup."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(ascii_text.lower().strip().split())


def lookup_zone_centroid(
    zone: str | None,
    municipality: str | None = None,
) -> tuple[float, float] | None:
    """Resolve fallback centroid coordinates from zone or municipality name."""
    norm_zone = _normalize_place(zone)
    if norm_zone:
        if norm_zone in MADRID_ZONE_CENTROIDS:
            return MADRID_ZONE_CENTROIDS[norm_zone]
        # Partial match against known zones (excluding generic "madrid")
        for key, coords in MADRID_ZONE_CENTROIDS.items():
            if key == "madrid":
                continue
            if key in norm_zone or (len(norm_zone) >= 4 and norm_zone in key):
                return coords

    norm_muni = _normalize_place(municipality)
    if norm_muni and norm_muni != "madrid":
        if norm_muni in MADRID_ZONE_CENTROIDS:
            return MADRID_ZONE_CENTROIDS[norm_muni]
        for key, coords in MADRID_ZONE_CENTROIDS.items():
            if key == "madrid":
                continue
            if key in norm_muni or (len(norm_muni) >= 4 and norm_muni in key):
                return coords

    if norm_zone == "madrid":
        return MADRID_ZONE_CENTROIDS["madrid"]

    return None


def _build_nominatim_query(
    address: str | None,
    zone: str | None,
    municipality: str,
) -> str:
    """Build a deduplicated comma-separated Nominatim search query."""
    parts: list[str] = []
    seen: set[str] = set()
    for raw in (address, zone, municipality, "Madrid", "Spain"):
        if not raw:
            continue
        cleaned = " ".join(raw.strip().split())
        norm = _normalize_place(cleaned)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        parts.append(cleaned)
    return ", ".join(parts)


def geocode_address(
    address: str | None,
    zone: str | None,
    municipality: str = "Madrid",
    user_agent: str = "MyRentMonitor/0.1",
    *,
    use_network: bool = True,
    timeout: float = 10.0,
) -> tuple[float, float] | None:
    """Geocode an address/zone in Madrid using Nominatim with local centroid fallback.

    Returns ``(latitude, longitude)`` or ``None`` if resolution fails.
    """
    has_query_input = bool(
        (address and address.strip())
        or (zone and zone.strip())
        or (_normalize_place(municipality) not in ("", "madrid"))
    )
    if not has_query_input:
        return None

    if use_network:
        query = _build_nominatim_query(address, zone, municipality)
        params = {
            "q": query,
            "format": "json",
            "limit": "1",
            "countrycodes": "es",
            "viewbox": MADRID_VIEWBOX,
            "bounded": "1",
        }
        headers = {
            "User-Agent": user_agent,
            "Accept": "application/json",
        }
        try:
            with httpx.Client(timeout=timeout, headers=headers) as client:
                response = client.get(NOMINATIM_SEARCH_URL, params=params)
                response.raise_for_status()
                results = response.json()
            if isinstance(results, list) and results:
                first = results[0]
                lat = float(first["lat"])
                lon = float(first["lon"])
                return (lat, lon)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Nominatim geocoding failed for %r: %s", query, exc)

    return lookup_zone_centroid(zone=zone, municipality=municipality)

"""OpenStreetMap Overpass API client for nearby Madrid public transit."""

from __future__ import annotations

import logging
import math
from typing import Any

import httpx

logger = logging.getLogger(__name__)

EARTH_RADIUS_M = 6_371_000.0
DEFAULT_OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_MIRROR_URLS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
)
# Bounding box covering Madrid capital and surrounding metropolitan municipalities
MADRID_BBOX: tuple[float, float, float, float] = (40.25, -3.95, 40.60, -3.35)
DEFAULT_USER_AGENT = "MyRentMonitor/0.1.0 (+https://github.com/myrentmonitor)"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


def _build_overpass_query(lat: float, lon: float, radius_m: int) -> str:
    """Build an Overpass QL query for Metro, Cercanías, and Bus stops."""
    return (
        f"[out:json][timeout:15];\n"
        f"(\n"
        f'  nwr["station"="subway"](around:{radius_m},{lat},{lon});\n'
        f'  node["railway"="subway_entrance"](around:{radius_m},{lat},{lon});\n'
        f'  nwr["network"~"Metro de Madrid",i](around:{radius_m},{lat},{lon});\n'
        f'  nwr["railway"="station"]["network"~"Cercan[ií]as",i](around:{radius_m},{lat},{lon});\n'
        f'  nwr["railway"="station"]["operator"~"Renfe",i](around:{radius_m},{lat},{lon});\n'
        f'  nwr["railway"="station"]["train"="yes"](around:{radius_m},{lat},{lon});\n'
        f'  node["highway"="bus_stop"](around:{radius_m},{lat},{lon});\n'
        f'  nwr["public_transport"="platform"]["bus"="yes"](around:{radius_m},{lat},{lon});\n'
        f");\n"
        f"out center tags;\n"
    )


def _extract_coords(element: dict[str, Any]) -> tuple[float, float] | None:
    """Extract (lat, lon) from an Overpass node, way, or relation element."""
    if "lat" in element and "lon" in element:
        try:
            return (float(element["lat"]), float(element["lon"]))
        except (TypeError, ValueError):
            return None
    center = element.get("center")
    if isinstance(center, dict) and "lat" in center and "lon" in center:
        try:
            return (float(center["lat"]), float(center["lon"]))
        except (TypeError, ValueError):
            return None
    return None


def _is_metro(tags: dict[str, Any]) -> bool:
    station = str(tags.get("station", "")).lower()
    railway = str(tags.get("railway", "")).lower()
    network = str(tags.get("network", "")).lower()
    subway = str(tags.get("subway", "")).lower()
    return (
        station == "subway"
        or railway == "subway_entrance"
        or "metro de madrid" in network
        or (railway == "station" and subway == "yes")
    )


def _is_cercanias(tags: dict[str, Any]) -> bool:
    railway = str(tags.get("railway", "")).lower()
    if railway != "station":
        return False
    network = str(tags.get("network", "")).lower()
    operator = str(tags.get("operator", "")).lower()
    train = str(tags.get("train", "")).lower()
    return (
        "cercanias" in network
        or "cercanías" in network
        or "renfe" in operator
        or train == "yes"
    )


def _is_bus_stop(tags: dict[str, Any]) -> bool:
    highway = str(tags.get("highway", "")).lower()
    pt = str(tags.get("public_transport", "")).lower()
    bus = str(tags.get("bus", "")).lower()
    return highway == "bus_stop" or (pt == "platform" and bus == "yes")


def _extract_lines(tags: dict[str, Any]) -> str | None:
    for key in ("line", "lines", "route_ref"):
        val = tags.get(key)
        if val:
            cleaned = ", ".join(
                part.strip()
                for part in str(val).replace(";", ",").split(",")
                if part.strip()
            )
            if cleaned:
                return cleaned
    return None


def parse_overpass_elements(
    lat: float,
    lon: float,
    elements: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse raw Overpass JSON elements into a structured transit summary dict."""
    nearest_metro: dict[str, Any] | None = None
    nearest_cercanias: dict[str, Any] | None = None
    bus_stops_within_300m = 0
    nearest_bus_distance_m: float | None = None
    seen_bus_keys: set[tuple[int, int]] = set()

    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags")
        if not isinstance(tags, dict):
            continue
        coords = _extract_coords(element)
        if coords is None:
            continue

        el_lat, el_lon = coords
        dist = haversine_m(lat, lon, el_lat, el_lon)
        name = tags.get("name") or tags.get("ref")

        if _is_metro(tags):
            lines = _extract_lines(tags)
            if nearest_metro is None or dist < nearest_metro["distance_m"]:
                nearest_metro = {
                    "name": str(name) if name else None,
                    "distance_m": round(dist, 1),
                    "lines": lines,
                }
            elif (
                abs(dist - nearest_metro["distance_m"]) < 1e-6
                and not nearest_metro.get("lines")
                and lines
            ):
                nearest_metro["lines"] = lines

        if _is_cercanias(tags):
            if nearest_cercanias is None or dist < nearest_cercanias["distance_m"]:
                nearest_cercanias = {
                    "name": str(name) if name else None,
                    "distance_m": round(dist, 1),
                }

        if _is_bus_stop(tags):
            if nearest_bus_distance_m is None or dist < nearest_bus_distance_m:
                nearest_bus_distance_m = round(dist, 1)
            if dist <= 300.0:
                # Deduplicate overlapping node+platform representations at ~10m precision
                bus_key = (round(el_lat * 10000), round(el_lon * 10000))
                if bus_key not in seen_bus_keys:
                    seen_bus_keys.add(bus_key)
                    bus_stops_within_300m += 1

    return {
        "nearest_metro": nearest_metro,
        "nearest_cercanias": nearest_cercanias,
        "nearest_metro_name": nearest_metro["name"] if nearest_metro else None,
        "nearest_metro_distance_m": (
            nearest_metro["distance_m"] if nearest_metro else None
        ),
        "nearest_metro_lines": nearest_metro["lines"] if nearest_metro else None,
        "nearest_cercanias_name": (
            nearest_cercanias["name"] if nearest_cercanias else None
        ),
        "nearest_cercanias_distance_m": (
            nearest_cercanias["distance_m"] if nearest_cercanias else None
        ),
        "bus_stops_within_300m": bus_stops_within_300m,
        "nearest_bus_distance_m": nearest_bus_distance_m,
    }


def query_nearby_transit(
    lat: float,
    lon: float,
    radius_m: int = 800,
    overpass_url: str = DEFAULT_OVERPASS_URL,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: float = 20.0,
) -> dict[str, Any] | None:
    """Query Overpass API for Metro, Cercanías, and Bus stops near ``(lat, lon)``.

    Returns a structured dictionary on success or ``None`` if the request fails.
    """
    query = _build_overpass_query(lat, lon, radius_m)
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=timeout, headers=headers) as client:
            response = client.post(overpass_url, data={"data": query})
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "Overpass transit query failed for (%.4f, %.4f): %s", lat, lon, exc
        )
        return None

    elements = payload.get("elements") if isinstance(payload, dict) else None
    if not isinstance(elements, list):
        logger.warning("Unexpected Overpass response payload for (%.4f, %.4f)", lat, lon)
        return None

    return parse_overpass_elements(lat, lon, elements)


def _build_regional_overpass_query(
    bbox: tuple[float, float, float, float] = MADRID_BBOX,
) -> str:
    """Build a single Overpass QL query fetching all transit stops in `bbox`."""
    south, west, north, east = bbox
    box = f"{south},{west},{north},{east}"
    return (
        f"[out:json][timeout:45];\n"
        f"(\n"
        f'  nwr["station"="subway"]({box});\n'
        f'  node["railway"="subway_entrance"]({box});\n'
        f'  nwr["network"~"Metro de Madrid",i]({box});\n'
        f'  nwr["railway"="station"]["network"~"Cercan[ií]as",i]({box});\n'
        f'  nwr["railway"="station"]["operator"~"Renfe",i]({box});\n'
        f'  nwr["railway"="station"]["train"="yes"]({box});\n'
        f'  node["highway"="bus_stop"]({box});\n'
        f'  nwr["public_transport"="platform"]["bus"="yes"]({box});\n'
        f");\n"
        f"out center tags;\n"
    )


def compact_overpass_network(elements: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """Compact raw Overpass regional elements into a lightweight serializable dict."""
    metros: list[dict[str, Any]] = []
    cercanias: list[dict[str, Any]] = []
    buses: list[list[float]] = []

    seen_metro: set[tuple[int, int, str]] = set()
    seen_cerc: set[tuple[int, int, str]] = set()
    seen_bus: set[tuple[int, int]] = set()

    for element in elements:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags")
        if not isinstance(tags, dict):
            continue
        coords = _extract_coords(element)
        if coords is None:
            continue

        el_lat, el_lon = round(coords[0], 5), round(coords[1], 5)
        name = str(tags.get("name") or tags.get("ref") or "").strip() or None

        if _is_metro(tags):
            m_key = (round(el_lat * 10000), round(el_lon * 10000), name or "")
            if m_key not in seen_metro:
                seen_metro.add(m_key)
                metros.append(
                    {
                        "lat": el_lat,
                        "lon": el_lon,
                        "name": name,
                        "lines": _extract_lines(tags),
                    }
                )

        if _is_cercanias(tags):
            c_key = (round(el_lat * 10000), round(el_lon * 10000), name or "")
            if c_key not in seen_cerc:
                seen_cerc.add(c_key)
                cercanias.append({"lat": el_lat, "lon": el_lon, "name": name})

        if _is_bus_stop(tags):
            b_key = (round(el_lat * 10000), round(el_lon * 10000))
            if b_key not in seen_bus:
                seen_bus.add(b_key)
                buses.append([el_lat, el_lon])

    return {"metro": metros, "cercanias": cercanias, "bus": buses}


def fetch_madrid_transit_network(
    overpass_url: str = DEFAULT_OVERPASS_URL,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: float = 50.0,
    bbox: tuple[float, float, float, float] = MADRID_BBOX,
) -> dict[str, list[Any]] | None:
    """Download the full Madrid transit network in one O(1) Overpass call with mirror fallback."""
    query = _build_regional_overpass_query(bbox)
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    urls: list[str] = []
    for candidate in (overpass_url, *OVERPASS_MIRROR_URLS):
        if candidate and candidate not in urls:
            urls.append(candidate)

    for url in urls:
        try:
            with httpx.Client(timeout=timeout, headers=headers) as client:
                response = client.post(url, data={"data": query})
                response.raise_for_status()
                payload = response.json()
            elements = payload.get("elements") if isinstance(payload, dict) else None
            if isinstance(elements, list) and elements:
                network = compact_overpass_network(elements)
                logger.info(
                    "Downloaded Madrid transit snapshot from %s (%d metro, %d cercanias, %d bus).",
                    url,
                    len(network["metro"]),
                    len(network["cercanias"]),
                    len(network["bus"]),
                )
                return network
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning(
                "Regional Overpass snapshot failed on %s: %s", url, exc
            )

    return None


class TransitNetworkIndex:
    """In-memory 0.01-deg spatial grid index for O(1) local transit proximity lookups."""

    CELL_SIZE_DEG = 0.01  # ~1.1 km lat x ~0.85 km lon in Madrid

    def __init__(
        self,
        network: dict[str, list[Any]],
        *,
        freshly_fetched: bool = False,
    ) -> None:
        self.freshly_fetched = freshly_fetched
        self._metro_grid: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._cerc_grid: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._bus_grid: dict[tuple[int, int], list[tuple[float, float]]] = {}

        for m in network.get("metro") or []:
            if isinstance(m, dict) and "lat" in m and "lon" in m:
                key = self._cell_for(float(m["lat"]), float(m["lon"]))
                self._metro_grid.setdefault(key, []).append(m)

        for c in network.get("cercanias") or []:
            if isinstance(c, dict) and "lat" in c and "lon" in c:
                key = self._cell_for(float(c["lat"]), float(c["lon"]))
                self._cerc_grid.setdefault(key, []).append(c)

        for b in network.get("bus") or []:
            if isinstance(b, (list, tuple)) and len(b) >= 2:
                blat, blon = float(b[0]), float(b[1])
                key = self._cell_for(blat, blon)
                self._bus_grid.setdefault(key, []).append((blat, blon))

    @classmethod
    def _cell_for(cls, lat: float, lon: float) -> tuple[int, int]:
        return (math.floor(lat / cls.CELL_SIZE_DEG), math.floor(lon / cls.CELL_SIZE_DEG))

    @classmethod
    def _neighbor_cells(
        cls, lat: float, lon: float, ring: int = 1
    ) -> list[tuple[int, int]]:
        cx, cy = cls._cell_for(lat, lon)
        return [
            (cx + dx, cy + dy)
            for dx in range(-ring, ring + 1)
            for dy in range(-ring, ring + 1)
        ]

    def query_nearby(
        self, lat: float, lon: float, radius_m: int = 1200
    ) -> dict[str, Any]:
        """Compute exact nearby Metro, Cercanías, and Bus metrics in memory."""
        ring = max(1, math.ceil(radius_m / 800.0))
        cells = self._neighbor_cells(lat, lon, ring=ring)

        nearest_metro: dict[str, Any] | None = None
        for cell in cells:
            for m in self._metro_grid.get(cell, ()):
                dist = haversine_m(lat, lon, float(m["lat"]), float(m["lon"]))
                if dist > radius_m:
                    continue
                if nearest_metro is None or dist < nearest_metro["distance_m"]:
                    nearest_metro = {
                        "name": m.get("name"),
                        "distance_m": round(dist, 1),
                        "lines": m.get("lines"),
                    }
                elif (
                    abs(dist - nearest_metro["distance_m"]) < 1e-6
                    and not nearest_metro.get("lines")
                    and m.get("lines")
                ):
                    nearest_metro["lines"] = m.get("lines")

        nearest_cercanias: dict[str, Any] | None = None
        for cell in cells:
            for c in self._cerc_grid.get(cell, ()):
                dist = haversine_m(lat, lon, float(c["lat"]), float(c["lon"]))
                if dist > radius_m:
                    continue
                if nearest_cercanias is None or dist < nearest_cercanias["distance_m"]:
                    nearest_cercanias = {
                        "name": c.get("name"),
                        "distance_m": round(dist, 1),
                    }

        bus_stops_within_300m = 0
        nearest_bus_distance_m: float | None = None
        for cell in self._neighbor_cells(lat, lon, ring=1):
            for blat, blon in self._bus_grid.get(cell, ()):
                dist = haversine_m(lat, lon, blat, blon)
                if dist > radius_m:
                    continue
                if nearest_bus_distance_m is None or dist < nearest_bus_distance_m:
                    nearest_bus_distance_m = round(dist, 1)
                if dist <= 300.0:
                    bus_stops_within_300m += 1

        return {
            "nearest_metro": nearest_metro,
            "nearest_cercanias": nearest_cercanias,
            "nearest_metro_name": nearest_metro["name"] if nearest_metro else None,
            "nearest_metro_distance_m": (
                nearest_metro["distance_m"] if nearest_metro else None
            ),
            "nearest_metro_lines": nearest_metro["lines"] if nearest_metro else None,
            "nearest_cercanias_name": (
                nearest_cercanias["name"] if nearest_cercanias else None
            ),
            "nearest_cercanias_distance_m": (
                nearest_cercanias["distance_m"] if nearest_cercanias else None
            ),
            "bus_stops_within_300m": bus_stops_within_300m,
            "nearest_bus_distance_m": nearest_bus_distance_m,
        }

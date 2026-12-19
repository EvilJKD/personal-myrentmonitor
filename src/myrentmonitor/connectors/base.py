"""Base connector interface, shared parsing helpers, and connector registry."""

from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import Any
from urllib.parse import urljoin

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.models import PropertyTypeLiteral, RawListing

MADRID_SURROUNDING_MUNICIPALITIES: dict[str, str] = {
    "getafe": "Getafe",
    "leganes": "Leganes",
    "pozuelo": "Pozuelo de Alarcon",
    "pozuelo de alarcon": "Pozuelo de Alarcon",
    "alcobendas": "Alcobendas",
    "alcorcon": "Alcorcon",
    "mostoles": "Mostoles",
    "fuenlabrada": "Fuenlabrada",
    "las rozas": "Las Rozas",
    "majadahonda": "Majadahonda",
    "san sebastian de los reyes": "San Sebastian de los Reyes",
    "rivas": "Rivas-Vaciamadrid",
    "rivas-vaciamadrid": "Rivas-Vaciamadrid",
    "coslada": "Coslada",
    "torrejon de ardoz": "Torrejon de Ardoz",
    "alcala de henares": "Alcala de Henares",
    "boadilla del monte": "Boadilla del Monte",
    "tres cantos": "Tres Cantos",
    "pinto": "Pinto",
    "parla": "Parla",
}

MADRID_CAPITAL_DISTRICTS: dict[str, str] = {
    "centro": "Centro",
    "malasana": "Centro",
    "chueca": "Centro",
    "lavapies": "Centro",
    "sol": "Centro",
    "la latina": "Centro",
    "chamberi": "Chamberi",
    "arganzuela": "Arganzuela",
    "delicias": "Arganzuela",
    "legazpi": "Arganzuela",
    "tetuan": "Tetuan",
    "cuatro caminos": "Tetuan",
    "retiro": "Retiro",
    "ibiza": "Retiro",
    "salamanca": "Salamanca",
    "goya": "Salamanca",
    "chamartin": "Chamartin",
    "moncloa": "Moncloa-Aravaca",
    "arguelles": "Moncloa-Aravaca",
    "latina": "Latina",
    "carabanchel": "Carabanchel",
    "usera": "Usera",
    "puente de vallecas": "Puente de Vallecas",
    "vallecas": "Puente de Vallecas",
    "moratalaz": "Moratalaz",
    "ciudad lineal": "Ciudad Lineal",
    "hortaleza": "Hortaleza",
    "villaverde": "Villaverde",
    "fuencarral": "Fuencarral-El Pardo",
    "san blas": "San Blas-Canillejas",
    "barajas": "Barajas",
    "vicalvaro": "Vicalvaro",
}


def strip_accents(text: str) -> str:
    """Return a lowercased, accent-stripped version of `text`."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower()


def normalize_property_type(
    text: str, rooms: int | None = None
) -> PropertyTypeLiteral:
    """Map Spanish/English listing text and room count to a canonical property type.

    Returns one of: ``room``, ``studio``, ``1br``, ``2br``, ``other``.
    """
    cleaned = re.sub(r"\s+", " ", strip_accents(text or "")).strip()

    # 1. Explicit room / shared flat signals take priority over room count.
    room_patterns = (
        r"^\s*habitacion\b",
        r"\balquiler\s+de\s+habitacion\b",
        r"(?<!\d )\bhabitacion\s+(?:en|luminosa|exterior|interior|amplia|doble|individual|privada|amueblada)\b",
        r"\bpiso\s+compartido\b",
        r"\bcompartid[oa]\b",
        r"\bcoliving\b",
        r"\broom\s+(?:in|for\s+rent)\b",
        r"\bshared\s+(?:flat|apartment)\b",
    )
    if any(re.search(pat, cleaned) for pat in room_patterns):
        return "room"

    # 2. Studio / loft signals.
    if re.search(r"\b(?:estudio|studio|loft)\b", cleaned):
        return "studio"

    # 3. Numeric room count when provided.
    if rooms is not None:
        if rooms == 0:
            return "studio"
        if rooms == 1:
            return "1br"
        if rooms == 2:
            return "2br"
        return "other"

    # 4. Infer bedroom count from text (e.g. "1 hab.", "2 dormitorios", "1br").
    match = re.search(
        r"\b(\d+)\s*(?:hab(?:itacion(?:es)?|\.)?|dorm(?:itorio(?:s)?|\.)?|br|bed(?:room)?s?)\b",
        cleaned,
    )
    if match:
        count = int(match.group(1))
        if count == 0:
            return "studio"
        if count == 1:
            return "1br"
        if count == 2:
            return "2br"
        return "other"

    # 5. Fallback: standalone mention of room/habitacion without count.
    if re.search(r"\b(?:habitacion|room)\b", cleaned):
        return "room"

    return "other"


def extract_price(text: str) -> float | None:
    """Extract a monthly rental price in EUR from Spanish/English text."""
    if not text:
        return None
    # Match patterns like "1.150 €/mes", "950€", "1,200 EUR", "850 €"
    match = re.search(
        r"(\d{1,2}[.,]\d{3}|\d{3,4})(?:[.,](\d{1,2}))?\s*(?:€|eur(?:os)?\b)",
        text,
        re.IGNORECASE,
    )
    if not match:
        # Also handle "€ 950" or "EUR 1.100"
        match = re.search(
            r"(?:€|eur)\s*(\d{1,2}[.,]\d{3}|\d{3,4})",
            text,
            re.IGNORECASE,
        )
    if not match:
        return None

    raw_num = match.group(1).replace(".", "").replace(",", "")
    try:
        value = float(raw_num)
    except ValueError:
        return None
    return value if value > 0 else None


def extract_sqm(text: str) -> float | None:
    """Extract surface area in square meters from text."""
    if not text:
        return None
    match = re.search(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*m(?:²|2\b)", text, re.IGNORECASE)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    return value if value > 0 else None


def infer_zone_and_municipality(
    text: str, fallback_zone: str = "Madrid"
) -> tuple[str, str]:
    """Infer `(zone, municipality)` from a location string or title."""
    cleaned = strip_accents(text or "")
    for key, muni in MADRID_SURROUNDING_MUNICIPALITIES.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return muni, muni
    for key, district in MADRID_CAPITAL_DISTRICTS.items():
        if re.search(rf"\b{re.escape(key)}\b", cleaned):
            return district, "Madrid"
    return fallback_zone or "Madrid", "Madrid"


_SHARED_SIGNALS = (
    r"\bpiso\s+compartido\b",
    r"\bcompartid[oa]\b",
    r"\bcompartir\b",
    r"\bcoliving\b",
    r"\bcompaner[oa]s?\b",
    r"\bshared\s+(?:flat|apartment|house)\b",
    r"\broommates?\b",
    r"\bflatmates?\b",
    r"\balquiler\s+de\s+habitacion\b",
    r"^\s*habitacion\b",
    r"(?<!\d )\bhabitacion\s+(?:en|luminosa|exterior|interior|amplia|doble|individual|privada|amueblada|grande)\b",
)

_ROOMMATE_COUNT_PATTERNS = (
    # "compartido con 2 personas", "compartir con 3 chicas", "convivir con 2 compañeros"
    r"\b(?:compartid[oa]|compartir|convivir|viven|somos)\s+(?:con\s+)?(\d{1,2})\s*"
    r"(?:companer[oa]s?|personas?|chicos?|chicas?|estudiantes?|inquilin[oa]s?|roommates?|flatmates?|mas)?\b",
    # "3 compañeros", "2 roommates"
    r"\b(\d{1,2})\s*(?:companer[oa]s?|roommates?|flatmates?)\b",
    # "máximo 3 personas", "max 4 inquilinos"
    r"\b(?:maximo|max\.?)\s*(\d{1,2})\s*(?:personas?|companer[oa]s?|inquilin[oa]s?)\b",
    # "3 personas en el piso", "4 estudiantes en total"
    r"\b(\d{1,2})\s*(?:personas?|chicos?|chicas?|estudiantes?)\s+(?:en\s+(?:el\s+)?piso|en\s+total)\b",
    # "piso de 3 habitaciones", "piso tranquilo de 3 habitaciones", "piso compartido de 4 dormitorios"
    r"\bpiso(?:\s+[a-z0-9]+){0,3}\s+de\s+(\d{1,2})\s*(?:hab(?:itacion(?:es)?|\.)?|dorm(?:itorio(?:s)?|\.)?)\b",
    # "3 habitaciones en total" / "4 dormitorios en el piso"
    r"\b(\d{1,2})\s*(?:hab(?:itacion(?:es)?|\.)?|dorm(?:itorio(?:s)?|\.)?)\s+(?:en\s+(?:el\s+)?piso|en\s+total)\b",
)

_PRIVATE_BATHROOM_NEGATIVE = (
    r"\bbano\s+compartido\b",
    r"\baseo\s+compartido\b",
    r"\bshared\s+bath(?:room)?\b",
    r"\bsin\s+bano\s+privado\b",
)

_PRIVATE_BATHROOM_POSITIVE = (
    r"\bbano\s+privado\b",
    r"\bbano\s+en\s+suite\b",
    r"\ben\s+suite\b",
    r"\bensuite\b",
    r"\baseo\s+propio\b",
    r"\bbano\s+propio\b",
    r"\bprivate\s+bath(?:room)?\b",
    r"\bown\s+bath(?:room)?\b",
)

_TERRACE_NEGATIVE = (
    r"\bsin\s+terraza\b",
    r"\bsin\s+balcon\b",
    r"\bno\s+tiene\s+terraza\b",
    r"\bno\s+(?:terrace|balcony)\b",
)

_TERRACE_POSITIVE = (
    r"\bterraza\b",
    r"\bbalcon(?:es)?\b",
    r"\bpatio\b",
    r"\batico\b",
    r"\bterrace\b",
    r"\bbalcony\b",
    r"\bsolarium\b",
)

_IGNORED_IMAGE_MARKERS = (
    "logo",
    "icon",
    "favicon",
    "avatar",
    "pixel",
    "spacer",
    "tracking",
    "tracker",
    "badge",
    "emoji",
    "sprite",
    "facebook",
    "twitter",
    "instagram",
    "linkedin",
    "youtube",
    "whatsapp",
    "appstore",
    "googleplay",
    "play-store",
    "apple-store",
    "1x1",
)


def extract_rental_attributes(
    title: str, description: str, property_type: str
) -> dict[str, bool | int | None]:
    """Extract standard v2 rental attributes from title, description, and property_type.

    Returns a dict with keys:
    - ``is_shared``: ``bool``
    - ``max_roommates``: ``int | None``
    - ``has_private_bathroom``: ``bool | None``
    - ``has_terrace``: ``bool | None``
    """
    combined = re.sub(
        r"\s+", " ", strip_accents(f"{title or ''} {description or ''}")
    ).strip()
    prop_clean = (property_type or "").strip().lower()

    is_shared = prop_clean == "room" or any(
        re.search(pat, combined) for pat in _SHARED_SIGNALS
    )

    max_roommates: int | None = None
    if is_shared:
        for pat in _ROOMMATE_COUNT_PATTERNS:
            match = re.search(pat, combined)
            if match:
                count = int(match.group(1))
                if 1 <= count <= 15:
                    max_roommates = count
                    break

    has_private_bathroom: bool | None = None
    if any(re.search(pat, combined) for pat in _PRIVATE_BATHROOM_NEGATIVE):
        has_private_bathroom = False
    elif any(re.search(pat, combined) for pat in _PRIVATE_BATHROOM_POSITIVE):
        has_private_bathroom = True

    has_terrace: bool | None = None
    if any(re.search(pat, combined) for pat in _TERRACE_NEGATIVE):
        has_terrace = False
    elif any(re.search(pat, combined) for pat in _TERRACE_POSITIVE):
        has_terrace = True

    return {
        "is_shared": is_shared,
        "max_roommates": max_roommates,
        "has_private_bathroom": has_private_bathroom,
        "has_terrace": has_terrace,
    }


def normalize_image_urls(
    candidates: Iterable[str | None],
    base_url: str | None = None,
    limit: int = 8,
) -> list[str]:
    """Clean, validate, deduplicate, and cap external image URLs."""
    results: list[str] = []
    seen: set[str] = set()

    for raw in candidates:
        if not raw or not isinstance(raw, str):
            continue
        url = raw.strip()
        if not url:
            continue
        lower = url.lower()
        if lower.startswith(("data:", "cid:", "javascript:", "blob:")):
            continue
        if url.startswith("//"):
            url = f"https:{url}"
        elif base_url and not lower.startswith(("http://", "https://")):
            url = urljoin(base_url, url)

        lower = url.lower()
        if not lower.startswith(("http://", "https://")):
            continue
        if lower.endswith(".svg") or ".svg?" in lower:
            continue
        if any(marker in lower for marker in _IGNORED_IMAGE_MARKERS):
            continue
        if url in seen:
            continue

        seen.add(url)
        results.append(url)
        if len(results) >= limit:
            break

    return results


def extract_image_urls_from_payload(
    item: dict[str, Any],
    base_url: str | None = None,
    limit: int = 8,
) -> list[str]:
    """Collect image URLs from common API/JSON listing fields (thumbnail, multimedia, images)."""
    raw_urls: list[str] = []

    def _collect(value: Any) -> None:
        if isinstance(value, str):
            raw_urls.append(value)
        elif isinstance(value, list):
            for entry in value:
                _collect(entry)
        elif isinstance(value, dict):
            for key in ("url", "src", "imageUrl", "fullUrl", "href"):
                val = value.get(key)
                if isinstance(val, str):
                    raw_urls.append(val)
            for nested_key in ("images", "photos", "multimedias"):
                nested = value.get(nested_key)
                if nested is not None:
                    _collect(nested)

    for field in ("multimedia", "multimedias", "images", "imageUrls", "photos", "thumbnail"):
        val = item.get(field)
        if val is not None:
            _collect(val)

    return normalize_image_urls(raw_urls, base_url=base_url, limit=limit)


def extract_image_urls_from_html_element(
    element: Any,
    base_url: str | None = None,
    limit: int = 8,
) -> list[str]:
    """Extract external image URLs from `<img>` tags inside a BeautifulSoup element."""
    if element is None:
        return []
    raw_urls: list[str] = []
    for img in element.find_all("img"):
        # Skip tiny tracking pixels when explicit dimensions are present
        width = str(img.get("width") or "").strip()
        height = str(img.get("height") or "").strip()
        if width.isdigit() and int(width) <= 20:
            continue
        if height.isdigit() and int(height) <= 20:
            continue

        for attr in ("data-src", "data-lazy", "data-original", "src"):
            val = img.get(attr)
            if isinstance(val, str) and val.strip():
                raw_urls.append(val.strip())
                break
        else:
            srcset = img.get("srcset") or img.get("data-srcset")
            if isinstance(srcset, str) and srcset.strip():
                first_entry = srcset.split(",")[0].strip().split()[0]
                if first_entry:
                    raw_urls.append(first_entry)

    return normalize_image_urls(raw_urls, base_url=base_url, limit=limit)


class BaseConnector(ABC):
    """Abstract base class for all rental listing ingestion connectors."""

    name: str = "base"

    @abstractmethod
    def is_configured(self, settings: Settings) -> bool:
        """Return True if this connector has the required credentials/config."""

    @abstractmethod
    def fetch(
        self, searches: list[SearchProfile], settings: Settings
    ) -> list[RawListing]:
        """Fetch and normalize listings matching the provided search profiles."""


def get_enabled_connectors(
    settings: Settings, include_mock: bool = False
) -> list[BaseConnector]:
    """Return all configured connectors (plus MockMadridConnector if requested)."""
    from myrentmonitor.connectors.aluni import AluniConnector
    from myrentmonitor.connectors.avalon import AvalonConnector
    from myrentmonitor.connectors.badi import BadiConnector
    from myrentmonitor.connectors.becasa import BeCasaConnector
    from myrentmonitor.connectors.comunidad_madrid import ComunidadMadridConnector
    from myrentmonitor.connectors.dflat import DflatConnector
    from myrentmonitor.connectors.erasmusplay import ErasmusPlayConnector
    from myrentmonitor.connectors.helphousing import HelpHousingConnector
    from myrentmonitor.connectors.homiii import HomiiiConnector
    from myrentmonitor.connectors.inlife import InlifeConnector
    from myrentmonitor.connectors.live4life import Live4LifeConnector
    from myrentmonitor.connectors.madrideasy import MadridEasyConnector
    from myrentmonitor.connectors.mock_connector import MockMadridConnector
    from myrentmonitor.connectors.muppy import MuppyConnector
    from myrentmonitor.connectors.nestar import NestarHomesConnector
    from myrentmonitor.connectors.testa import TestaHomesConnector
    from myrentmonitor.connectors.vivenio import VivenioConnector

    candidates: list[BaseConnector] = [
        HomiiiConnector(),
        BadiConnector(),
        MadridEasyConnector(),
        ErasmusPlayConnector(),
        AluniConnector(),
        ComunidadMadridConnector(),
        HelpHousingConnector(),
        BeCasaConnector(),
        AvalonConnector(),
        VivenioConnector(),
        TestaHomesConnector(),
        NestarHomesConnector(),
        InlifeConnector(),
        Live4LifeConnector(),
        MuppyConnector(),
        DflatConnector(),
    ]
    enabled = [conn for conn in candidates if conn.is_configured(settings)]
    if include_mock:
        enabled.append(MockMadridConnector())
    return enabled

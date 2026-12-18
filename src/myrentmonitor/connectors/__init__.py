"""Data ingestion connectors for MyRentMonitor (Homiii, Badi, MadridEasy, Erasmus Play, and Aluni)."""

from myrentmonitor.connectors.aluni import (
    ALUNI_SEARCH_API_URL,
    AluniConnector,
    build_aluni_search_payload,
    parse_aluni_item,
    parse_aluni_response,
)
from myrentmonitor.connectors.badi import (
    BadiConnector,
    extract_badi_guest_token,
    parse_badi_room_detail,
    parse_badi_search_card,
    parse_badi_search_response,
)
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    get_enabled_connectors,
    normalize_image_urls,
    normalize_property_type,
)
from myrentmonitor.connectors.erasmusplay import (
    ERASMUSPLAY_COUNT_API_URL,
    ERASMUSPLAY_LIST_API_URL,
    ErasmusPlayConnector,
    parse_erasmusplay_item,
    parse_erasmusplay_response,
)
from myrentmonitor.connectors.homiii import (
    HomiiiConnector,
    parse_homiii_json,
)
from myrentmonitor.connectors.madrideasy import (
    MadridEasyConnector,
    parse_madrideasy_detail_html,
    parse_madrideasy_search_response,
)
from myrentmonitor.connectors.mock_connector import MockMadridConnector

__all__ = [
    "ALUNI_SEARCH_API_URL",
    "AluniConnector",
    "BadiConnector",
    "BaseConnector",
    "ERASMUSPLAY_COUNT_API_URL",
    "ERASMUSPLAY_LIST_API_URL",
    "ErasmusPlayConnector",
    "HomiiiConnector",
    "MadridEasyConnector",
    "MockMadridConnector",
    "build_aluni_search_payload",
    "extract_badi_guest_token",
    "extract_rental_attributes",
    "get_enabled_connectors",
    "normalize_image_urls",
    "normalize_property_type",
    "parse_aluni_item",
    "parse_aluni_response",
    "parse_badi_room_detail",
    "parse_badi_search_card",
    "parse_badi_search_response",
    "parse_erasmusplay_item",
    "parse_erasmusplay_response",
    "parse_homiii_json",
    "parse_madrideasy_detail_html",
    "parse_madrideasy_search_response",
]

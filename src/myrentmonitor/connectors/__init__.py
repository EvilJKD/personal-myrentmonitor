"""Data ingestion connectors for MyRentMonitor."""

from myrentmonitor.connectors.apify_connector import (
    ApifyConnector,
    normalize_apify_fotocasa_item,
    normalize_apify_idealista_item,
)
from myrentmonitor.connectors.badi import (
    BadiConnector,
    parse_badi_html,
    parse_badi_json,
)
from myrentmonitor.connectors.base import (
    BaseConnector,
    extract_rental_attributes,
    get_enabled_connectors,
    normalize_image_urls,
    normalize_property_type,
)
from myrentmonitor.connectors.direct_scrapers import (
    FotocasaPublicConnector,
    PisosComConnector,
    parse_fotocasa_html,
    parse_fotocasa_json,
    parse_pisos_com_html,
)
from myrentmonitor.connectors.email_alerts import (
    EmailAlertsConnector,
    parse_alert_email,
    parse_badi_email_html,
    parse_fotocasa_email_html,
    parse_idealista_email_html,
)
from myrentmonitor.connectors.idealista_api import (
    IdealistaApiConnector,
    parse_idealista_api_item,
)
from myrentmonitor.connectors.mock_connector import MockMadridConnector
from myrentmonitor.connectors.scrapingbee_idealista import (
    ScrapingBeeIdealistaConnector,
    build_idealista_search_urls,
    parse_idealista_search_html,
)

__all__ = [
    "ApifyConnector",
    "BadiConnector",
    "BaseConnector",
    "EmailAlertsConnector",
    "FotocasaPublicConnector",
    "IdealistaApiConnector",
    "MockMadridConnector",
    "PisosComConnector",
    "ScrapingBeeIdealistaConnector",
    "build_idealista_search_urls",
    "extract_rental_attributes",
    "get_enabled_connectors",
    "normalize_apify_fotocasa_item",
    "normalize_apify_idealista_item",
    "normalize_image_urls",
    "normalize_property_type",
    "parse_alert_email",
    "parse_badi_email_html",
    "parse_badi_html",
    "parse_badi_json",
    "parse_fotocasa_email_html",
    "parse_fotocasa_html",
    "parse_fotocasa_json",
    "parse_idealista_api_item",
    "parse_idealista_email_html",
    "parse_idealista_search_html",
    "parse_pisos_com_html",
]

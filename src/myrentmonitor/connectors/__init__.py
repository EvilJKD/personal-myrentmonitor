"""Data ingestion connectors for MyRentMonitor (Homiii and Badi)."""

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
from myrentmonitor.connectors.email_alerts import (
    EmailAlertsConnector,
    parse_alert_email,
    parse_badi_email_html,
)
from myrentmonitor.connectors.homiii import (
    HomiiiConnector,
    parse_homiii_json,
)
from myrentmonitor.connectors.mock_connector import MockMadridConnector

__all__ = [
    "BadiConnector",
    "BaseConnector",
    "EmailAlertsConnector",
    "HomiiiConnector",
    "MockMadridConnector",
    "extract_rental_attributes",
    "get_enabled_connectors",
    "normalize_image_urls",
    "normalize_property_type",
    "parse_alert_email",
    "parse_badi_email_html",
    "parse_badi_html",
    "parse_badi_json",
    "parse_homiii_json",
]

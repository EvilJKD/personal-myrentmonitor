"""Offline tests for data ingestion connectors and shared normalization helpers."""

from __future__ import annotations

import pytest

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.badi import _is_blocked_response
from myrentmonitor.connectors.base import normalize_property_type
from myrentmonitor.connectors.mock_connector import MockMadridConnector


def test_mock_madrid_connector_returns_diverse_listings(
    sample_search_profile: SearchProfile, sample_settings: Settings
) -> None:
    connector = MockMadridConnector()
    assert connector.is_configured(sample_settings) is True

    listings = connector.fetch([sample_search_profile], sample_settings)
    assert len(listings) == 18

    zones = {item.zone for item in listings}
    assert {"Centro", "Chamberi", "Arganzuela", "Tetuan", "Retiro", "Getafe", "Leganes"}.issubset(
        zones
    )

    prop_types = {item.property_type for item in listings}
    assert {"room", "studio", "1br", "2br"}.issubset(prop_types)

    for item in listings:
        assert item.source == "mock_madrid"
        assert item.price > 0
        assert item.url.startswith("https://")
        assert item.latitude is not None
        assert item.longitude is not None


@pytest.mark.parametrize(
    ("text", "rooms", "expected"),
    [
        ("Habitación luminosa en piso compartido", None, "room"),
        ("Alquiler de habitación en Chamberí", 3, "room"),
        ("Room in shared flat near Sol", 1, "room"),
        ("Estudio reformado en Malasaña", None, "studio"),
        ("Loft moderno junto a Cuatro Caminos", 1, "studio"),
        ("Piso exterior en Delicias", 0, "studio"),
        ("Piso exterior en Delicias", 1, "1br"),
        ("Apartamento de 1 dormitorio en Retiro", None, "1br"),
        ("Piso de 2 habitaciones en Getafe", None, "2br"),
        ("Piso luminoso en Pozuelo", 2, "2br"),
        ("Piso familiar de 3 dormitorios", 3, "other"),
        ("Local comercial en planta calle", None, "other"),
    ],
)
def test_normalize_property_type(
    text: str, rooms: int | None, expected: str
) -> None:
    assert normalize_property_type(text, rooms=rooms) == expected


def test_is_blocked_response_detection() -> None:
    assert _is_blocked_response(403, "Forbidden") is True
    assert _is_blocked_response(429, "Too Many Requests") is True
    assert _is_blocked_response(200, "<html>Just a moment... Cloudflare</html>") is True
    assert _is_blocked_response(200, "<html>Please solve captcha</html>") is True
    assert _is_blocked_response(200, "<html><div class='room-card'>900 €</div></html>") is False

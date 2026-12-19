"""Offline unit tests for the Inlife Housing JSON connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.inlife import (
    INLIFE_SEARCH_API_URL,
    InlifeConnector,
    parse_inlife_hit,
    parse_inlife_response,
)


def _sample_hit(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "ff139a24-21c7-4ce3-8e72-2059556fa2b9",
        "room_id": "e8787209-1678-41cb-b2c3-54b7a2b28c1b",
        "minRent": 600,
        "maxRent": 600,
        "region": "Madrid",
        "neighborhood": "Chamberí",
        "address": "Calle de Fuencarral 100",
        "coordinates": {"lat": 40.431, "lon": -3.703},
        "elevator": True,
        "billsIncluded": True,
        "wifi": True,
        "cleaningLady": "yes",
        "bedrooms": 3,
        "has_rooms": True,
        "accommodation": "rooms",
        "firstAvailability": "2026-12-19T12:45:13.577Z",
        "metro_lines": ["1", "10"],
        "universities": ["UCM"],
        "photos": ["_house1_md.jpg"],
        "room_photos": ["_room1_md.jpg"],
        "title": {"es": "Habitación luminosa en Chamberí"},
        "url_slugs": {"es": "habitacion-luminosa-en-chamberi-e8787209"},
        "room": {
            "id": "e8787209-1678-41cb-b2c3-54b7a2b28c1b",
            "rent": 580,
            "privateBathroom": True,
            "balcony": True,
            "ac": True,
            "firstAvailability": "2026-12-19T12:45:13.577Z",
            "photos": ["_room1_md.jpg"],
            "url_slugs": {"es": "habitacion-luminosa-en-chamberi-e8787209"},
        },
    }
    base.update(overrides)
    return base


def test_parse_inlife_hit_room_and_non_madrid_filter() -> None:
    item = parse_inlife_hit(_sample_hit())
    assert item is not None
    assert item.external_id == "e8787209-1678-41cb-b2c3-54b7a2b28c1b"
    assert item.source == "inlife"
    assert item.property_type == "room"
    assert item.is_shared is True
    assert item.price == 580.0
    assert item.zone == "Chamberi"
    assert item.municipality == "Madrid"
    assert item.latitude == 40.431
    assert item.longitude == -3.703
    assert item.max_roommates == 3
    assert item.has_elevator is True
    assert item.has_private_bathroom is True
    assert item.has_terrace is True
    assert item.is_furnished is True
    assert item.available_from == date(2026, 12, 19)
    assert (
        item.url
        == "https://www.inlifehousing.com/es/house/habitacion-luminosa-en-chamberi-e8787209"
    )
    assert item.image_urls[0] == (
        "https://inlife-new.s3.eu-west-1.amazonaws.com/houses/"
        "ff139a24-21c7-4ce3-8e72-2059556fa2b9_room1_md.jpg"
    )
    assert "Gastos incluidos." in item.description

    # Non-Madrid region is excluded
    assert parse_inlife_hit(_sample_hit(region="Lisboa")) is None


def test_inlife_connector_fetch_filters_and_handles_errors() -> None:
    connector = InlifeConnector(max_pages=2)
    settings = Settings(_env_file=None)
    profile = SearchProfile(
        id="chamberi_rooms",
        name="Chamberi rooms",
        enabled=True,
        zones=["Chamberi"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        living_arrangement="shared",
        max_roommates=3,
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
    )

    payload = {
        "total": 2,
        "hits": [
            _sample_hit(),
            _sample_hit(
                room_id="other-room",
                neighborhood="Salamanca",
                address="Calle Serrano 10",
                room={"id": "other-room", "rent": 900, "privateBathroom": False},
            ),
        ],
    }

    with respx.mock(assert_all_called=True) as mock:
        mock.get(INLIFE_SEARCH_API_URL).mock(
            return_value=httpx.Response(200, json=payload)
        )
        results = connector.fetch([profile], settings)

    assert len(results) == 1
    assert results[0].external_id == "e8787209-1678-41cb-b2c3-54b7a2b28c1b"

    with respx.mock(assert_all_called=True) as mock:
        mock.get(INLIFE_SEARCH_API_URL).mock(return_value=httpx.Response(500))
        assert connector.fetch([], settings) == []
    assert parse_inlife_response(None) == ([], 0)

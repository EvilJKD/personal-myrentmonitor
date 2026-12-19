"""Offline unit tests for the Live4Life REST JSON connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.live4life import (
    LIVE4LIFE_CARDS_API_URL,
    Live4LifeConnector,
    parse_live4life_item,
    parse_live4life_response,
)


def _sample_room() -> dict[str, object]:
    return {
        "id": 11991,
        "slug_property": "paseo-de-extremadura-madrid-11991",
        "type_property": "FR",
        "type_property_display": "Habitación en piso compartido",
        "rooms": 3,
        "bathrooms": 1,
        "price": "570.00",
        "square_meters": 84,
        "stay_min": 12,
        "stay_max": 0,
        "is_verified": True,
        "address": {
            "city": "Madrid",
            "zone": "Madrid",
            "neighborhood": "Chamberí",
            "street": "Calle de Bravo Murillo",
            "latitude": 40.434,
            "longitude": -3.704,
        },
        "date_available": "2026-12-19",
        "media_property": [
            {
                "id": 1,
                "image": "property/property_11991/images/33.jpg",
                "optimized": {"small_webp": "property/property_11991/images/33_small.webp"},
            }
        ],
    }


def _sample_studio() -> dict[str, object]:
    return {
        "id": 13099,
        "slug_property": "calle-atocha-madrid-13099",
        "type_property": "ST",
        "type_property_display": "Estudio",
        "rooms": 1,
        "bathrooms": 1,
        "price": "980.00",
        "square_meters": 35,
        "stay_min": 11,
        "stay_max": 12,
        "is_verified": True,
        "address": {
            "city": "Madrid",
            "zone": "Madrid",
            "neighborhood": "Centro",
            "street": "Calle de Atocha",
            "latitude": 40.412,
            "longitude": -3.699,
        },
        "date_available": "2027-01-01",
        "media_property": [],
    }


def test_parse_live4life_room_and_studio() -> None:
    room = parse_live4life_item(_sample_room())
    assert room is not None
    assert room.external_id == "11991"
    assert room.source == "live4life"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 570.0
    assert room.size_sqm is None  # flat total sqm not mistakenly assigned to room
    assert room.max_roommates == 3
    assert room.zone == "Chamberi"
    assert room.available_from == date(2026, 12, 19)
    assert (
        room.url
        == "https://live4life.com/madrid/habitacion-en-piso-compartido/paseo-de-extremadura-madrid-11991"
    )
    assert room.image_urls == [
        "https://live4life.com/media/property/property_11991/images/33_small.webp"
    ]

    studio = parse_live4life_item(_sample_studio())
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.is_shared is False
    assert studio.size_sqm == 35.0
    assert studio.zone == "Centro"
    assert studio.url == "https://live4life.com/madrid/studio/calle-atocha-madrid-13099"


def test_live4life_connector_fetch_filters_and_errors() -> None:
    connector = Live4LifeConnector(max_pages=2)
    settings = Settings(_env_file=None)
    profile = SearchProfile(
        id="centro_studios",
        name="Centro studios",
        enabled=True,
        zones=["Centro"],
        property_types=["studio"],
        min_price=750,
        max_price=1200,
        min_sqm=30,
        living_arrangement="entire_place",
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(LIVE4LIFE_CARDS_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={"count": 2, "next": None, "results": [_sample_room(), _sample_studio()]},
            )
        )
        results = connector.fetch([profile], settings)

    assert len(results) == 1
    assert results[0].external_id == "13099"

    with respx.mock(assert_all_called=True) as mock:
        mock.get(LIVE4LIFE_CARDS_API_URL).mock(return_value=httpx.Response(503))
        assert connector.fetch([], settings) == []
    assert parse_live4life_response(None) == ([], False, 0)

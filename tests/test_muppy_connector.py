"""Offline unit tests for the Muppy Coliving Worker JSON connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.muppy import (
    MUPPY_API_URL,
    MuppyConnector,
    parse_muppy_response,
)


def _sample_muppy_payload() -> dict[str, object]:
    return {
        "meta": {
            "current_page": 1,
            "next_page": None,
            "total_count": 2,
            "total_pages": 1,
            "has_next_page": False,
        },
        "homes": [
            {
                "id": 91,
                "alias": "Chamberí 7",
                "city": "Madrid",
                "district": "Chamberí",
                "reduced_address": "Calle Santa Engracia 7",
                "latitude": 40.432,
                "longitude": -3.701,
                "bedrooms": 4,
                "bathrooms": 2,
                "square_meters": 140,
            },
            {
                "id": 99,
                "alias": "Valencia 1",
                "city": "Valencia",
                "district": "Ruzafa",
                "reduced_address": "Calle Sueca 1",
                "latitude": 39.46,
                "longitude": -0.37,
                "bedrooms": 3,
                "bathrooms": 1,
                "square_meters": 90,
            },
        ],
        "rooms": [
            {
                "id": 961,
                "home_id": 91,
                "home_ref": 4,
                "size": 12,
                "price": 798.0,
                "min_monthly_price": 620.0,
                "bathroom": True,
                "balcony": True,
                "exterior": True,
                "couples": False,
                "available_from": "2026-12-19",
                "images": [
                    {"order": 2, "url": "https://cdn.example.com/2.jpg"},
                    {"order": 1, "url": "https://cdn.example.com/1.jpg"},
                ],
            },
            {
                "id": 999,
                "home_id": 99,
                "home_ref": 1,
                "size": 11,
                "price": 500.0,
                "min_monthly_price": 500.0,
                "bathroom": False,
                "balcony": False,
                "available_from": "2026-12-19",
                "images": [],
            },
        ],
    }


def test_parse_muppy_response_joins_homes_and_filters_non_madrid() -> None:
    listings, has_next, total = parse_muppy_response(_sample_muppy_payload())

    assert has_next is False
    assert total == 2
    assert len(listings) == 1

    room = listings[0]
    assert room.external_id == "961"
    assert room.source == "muppy"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 620.0
    assert room.size_sqm == 12.0
    assert room.zone == "Chamberi"
    assert room.municipality == "Madrid"
    assert room.latitude == 40.432
    assert room.longitude == -3.701
    assert room.max_roommates == 4
    assert room.has_private_bathroom is True
    assert room.has_terrace is True
    assert room.is_furnished is True
    assert room.available_from == date(2026, 12, 19)
    assert room.url == "https://muppy.com/es/coliving/booking?house_id=91&room_id=961"
    assert room.image_urls == [
        "https://cdn.example.com/1.jpg",
        "https://cdn.example.com/2.jpg",
    ]


def test_muppy_connector_fetch_and_error_handling() -> None:
    connector = MuppyConnector(max_pages=2)
    settings = Settings(_env_file=None)
    profile = SearchProfile(
        id="chamberi_rooms",
        name="Chamberi rooms",
        enabled=True,
        zones=["Chamberi"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        min_sqm=10,
        private_bathroom_only=True,
        terrace_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(MUPPY_API_URL).mock(
            return_value=httpx.Response(200, json=_sample_muppy_payload())
        )
        results = connector.fetch([profile], settings)

    assert len(results) == 1
    assert results[0].external_id == "961"

    with respx.mock(assert_all_called=True) as mock:
        mock.get(MUPPY_API_URL).mock(return_value=httpx.Response(500))
        assert connector.fetch([], settings) == []
    assert parse_muppy_response(None) == ([], False, 0)

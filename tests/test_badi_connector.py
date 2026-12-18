"""Offline unit tests for the Badi JSON API connector."""

from __future__ import annotations

import json
from datetime import date

import pytest
import respx
from httpx import Response

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.badi import (
    _BADI_API_URL,
    _BADI_BOOTSTRAP_URL,
    _BADI_ROOM_DETAIL_URL,
    BadiConnector,
    extract_badi_guest_token,
    parse_badi_room_detail,
    parse_badi_search_response,
)
from myrentmonitor.connectors.base import get_enabled_connectors


def _make_bootstrap_html(token: str = "guest_tok_123", exp_ms: int = 1893456000000) -> str:
    state = {
        "Auth": {
            "access_token": token,
            "token_type": "Bearer",
            "expirationTime": exp_ms,
            "user_id": 0,
        }
    }
    return (
        "<html><head>"
        f"<script>window.$REACTBASE_STATE = {json.dumps(state)};</script>"
        "</head><body></body></html>"
    )


def test_extract_badi_guest_token() -> None:
    token, expires_at = extract_badi_guest_token(
        _make_bootstrap_html("abc123token", 1893456000000)
    )
    assert token == "abc123token"
    assert expires_at == pytest.approx(1893456000.0)

    assert extract_badi_guest_token("<html><body>No state</body></html>") == (None, None)
    assert extract_badi_guest_token(
        "<script>window.$REACTBASE_STATE = {broken json</script>"
    ) == (None, None)


def test_parse_badi_search_response_rooms_and_entire_places() -> None:
    payload = {
        "data": {
            "results": [
                {
                    "type": "room_card",
                    "attributes": {
                        "room_id": 1271205,
                        "marker": {
                            "lat": 40.405958,
                            "lng": -3.678643,
                            "label": {"content": "711 €"},
                        },
                        "headline": {"content": "Habitación soleada en Retiro"},
                        "subheading": {
                            "content": "HABITACIÓN PRIVADA · 3 COMPAÑEROS DE PISO"
                        },
                        "labels": [{"content": "BADI PLUS"}],
                        "extra_info": [
                            {
                                "title": {"content": "Precio"},
                                "body": {"content": "8\u03360\u03365\u0336 \u0336€\u0336 711 €/mes"},
                            }
                        ],
                        "pictures": {
                            "items": [
                                {"url": "https://cdn.badi.com/1271205/1.jpg"},
                                {"url": "https://cdn.badi.com/1271205/2.jpg"},
                            ]
                        },
                    },
                },
                {
                    "type": "room_card",
                    "attributes": {
                        "room_id": 1370170,
                        "marker": {
                            "lat": 40.472565,
                            "lng": -3.692335,
                            "label": {"content": "1.890 €"},
                        },
                        "headline": {"content": "Casa Zafiro | 1BR Apartment en Tetuán"},
                        "subheading": {"content": "ALOJAMIENTO ENTERO · 65 M²"},
                        "labels": [{"content": "Desde 17 Dec 2026"}],
                        "pictures": {
                            "items": [{"url": "https://cdn.badi.com/1370170/1.jpg"}]
                        },
                    },
                },
                {
                    "type": "promo_banner",
                    "attributes": {"title": "Ignored"},
                },
            ],
            "next_token": "eyJwYWdlIjoyfQ==",
        },
        "metadata": {"geo": {"city": "Madrid"}},
    }

    listings, next_token = parse_badi_search_response(payload)
    assert next_token == "eyJwYWdlIjoyfQ=="
    assert len(listings) == 2

    room, flat = listings
    assert room.external_id == "1271205"
    assert room.source == "badi"
    assert room.url == "https://badi.com/es/rooms/1271205"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 711.0
    assert room.zone == "Retiro"
    assert room.max_roommates == 3
    assert room.image_urls == [
        "https://cdn.badi.com/1271205/1.jpg",
        "https://cdn.badi.com/1271205/2.jpg",
    ]

    assert flat.external_id == "1370170"
    assert flat.property_type == "1br"
    assert flat.is_shared is False
    assert flat.price == 1890.0
    assert flat.size_sqm == 65.0
    assert flat.zone == "Tetuan"
    assert flat.max_roommates is None
    assert flat.has_private_bathroom is True
    assert flat.available_from == date(2026, 12, 17)


def test_parse_badi_room_detail_room_and_entire_apartments() -> None:
    room_detail = {
        "id": 1271205,
        "title": "Room Goitia at Casa Almudena",
        "description": "Stylish 5-bedroom apartment near Retiro Park.",
        "display_address": "Calle de Valderribas, Madrid, España",
        "street": "Calle de Valderribas",
        "city": "Madrid",
        "postal_code": "28007",
        "latitude": 40.405958,
        "longitude": -3.678643,
        "available_from": "2027-01-15",
        "place_type": 1,
        "size": 14,
        "flat_size": 105,
        "lift": False,
        "bathrooms": 2,
        "toilets": 0,
        "double_bedrooms": 4,
        "single_bedrooms": 1,
        "male_tenants": 2,
        "female_tenants": 1,
        "non_binary_tenants": 0,
        "min_days": 30,
        "max_days": 330,
        "room_amenities": {
            "elements": [
                {"content": "Amueblada", "icon": "furnished"},
                {"content": "Baño privado", "icon": "private_bathroom"},
            ]
        },
        "flat_amenities": {
            "elements": [{"content": "Balcón", "icon": "balcony"}]
        },
        "prices_attributes": [
            {
                "price": 711,
                "bills_included": False,
                "agency_fee": "yes",
            }
        ],
        "monthly_prices": {"current": 711, "previous": 805},
        "pictures": [
            {
                "url": "",
                "original_url": "",
                "width_500_url": "https://cdn.badi.com/500_1.jpg",
                "width_1080_url": "https://cdn.badi.com/1080_1.jpg",
            }
        ],
    }

    room = parse_badi_room_detail(room_detail)
    assert room is not None
    assert room.external_id == "1271205"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 711.0
    assert room.size_sqm == 14.0
    assert room.zone == "Retiro"
    assert room.municipality == "Madrid"
    assert room.address == "Calle de Valderribas, Madrid, España"
    assert room.available_from == date(2027, 1, 15)
    assert room.has_elevator is False
    assert room.is_furnished is True
    assert room.has_private_bathroom is True
    assert room.has_terrace is True
    assert room.max_roommates == 3
    assert room.bathrooms == 2
    assert room.image_urls == ["https://cdn.badi.com/1080_1.jpg"]
    assert "Gastos no incluidos." in room.description
    assert "Comisión de agencia: sí." in room.description
    assert "Estancia temporal" in room.description

    entire_1br_detail = {
        "id": 1370170,
        "title": "Casa Zafiro | 1BR Apartment",
        "description": "Modern apartment in Chamberí.",
        "display_address": "Calle de Bravo Murillo, Madrid, España",
        "city": "Madrid",
        "latitude": 40.435,
        "longitude": -3.704,
        "place_type": 2,
        "size": 0,
        "flat_size": 65,
        "lift": True,
        "bathrooms": 1,
        "toilets": 0,
        "double_bedrooms": 1,
        "single_bedrooms": 0,
        "flat_amenities": {
            "elements": [{"content": "Amueblado", "icon": "entire_place_furnished"}]
        },
        "prices_attributes": [
            {"price": 1890, "bills_included": True, "agency_fee": "no"}
        ],
        "monthly_prices": {"current": 1890, "previous": None},
        "pictures": [{"width_1080_url": "https://cdn.badi.com/1080_flat.jpg"}],
    }

    flat_1br = parse_badi_room_detail(entire_1br_detail)
    assert flat_1br is not None
    assert flat_1br.property_type == "1br"
    assert flat_1br.is_shared is False
    assert flat_1br.price == 1890.0
    assert flat_1br.size_sqm == 65.0
    assert flat_1br.rooms == 1
    assert flat_1br.zone == "Chamberi"
    assert flat_1br.has_elevator is True
    assert flat_1br.is_furnished is True
    assert flat_1br.has_private_bathroom is True
    assert flat_1br.max_roommates is None
    assert "Gastos incluidos." in flat_1br.description
    assert "Sin comisión de agencia." in flat_1br.description

    # Studio (0 bedrooms) and 2BR (1 double + 1 single)
    studio = parse_badi_room_detail(
        {
            **entire_1br_detail,
            "id": 1370171,
            "title": "Estudio luminoso en Sol",
            "double_bedrooms": 0,
            "single_bedrooms": 0,
            "flat_size": 34,
        }
    )
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.is_shared is False

    flat_2br = parse_badi_room_detail(
        {
            **entire_1br_detail,
            "id": 1370172,
            "title": "Piso reformado en Retiro",
            "double_bedrooms": 1,
            "single_bedrooms": 1,
            "flat_size": 78,
        }
    )
    assert flat_2br is not None
    assert flat_2br.property_type == "2br"
    assert flat_2br.rooms == 2
    assert flat_2br.is_shared is False


def test_badi_connector_fetch_paginated_detail_enrichment_and_errors(
    sample_search_profile: SearchProfile, sample_settings: Settings
) -> None:
    connector = BadiConnector(max_pages=2, fetch_details=True, max_detail_fetches=10)

    page1 = {
        "data": {
            "results": [
                {
                    "type": "room_card",
                    "attributes": {
                        "room_id": 901001,
                        "marker": {"lat": 40.433, "lng": -3.701, "label": {"content": "575 €"}},
                        "headline": {"content": "Habitación en Chamberí"},
                        "subheading": {"content": "HABITACIÓN PRIVADA · 2 COMPAÑEROS DE PISO"},
                    },
                }
            ],
            "next_token": "cursor_page_2",
        }
    }
    page2 = {
        "data": {
            "results": [
                {
                    "type": "room_card",
                    "attributes": {
                        "room_id": 901002,
                        "marker": {"lat": 40.460, "lng": -3.699, "label": {"content": "1.350 €"}},
                        "headline": {"content": "Piso 1 hab en Tetuán"},
                        "subheading": {"content": "ALOJAMIENTO ENTERO · 52 M²"},
                    },
                }
            ],
            "next_token": None,
        }
    }
    detail_1 = {
        "id": 901001,
        "title": "Habitación soleada en Chamberí",
        "description": "Exterior con ascensor.",
        "city": "Madrid",
        "latitude": 40.433,
        "longitude": -3.701,
        "place_type": 1,
        "size": 15,
        "lift": True,
        "monthly_prices": {"current": 575},
        "pictures": [{"width_1080_url": "https://cdn.badi.com/901001.jpg"}],
    }

    with respx.mock(assert_all_called=True) as mock:
        mock.get(_BADI_BOOTSTRAP_URL).mock(
            return_value=Response(200, text=_make_bootstrap_html("tok_live"))
        )
        search_route = mock.get(_BADI_API_URL).mock(
            side_effect=[
                Response(200, json=page1),
                Response(200, json=page2),
            ]
        )
        mock.get(_BADI_ROOM_DETAIL_URL.format(room_id=901001)).mock(
            return_value=Response(200, json=detail_1)
        )
        # Detail 404 falls back gracefully to card listing
        mock.get(_BADI_ROOM_DETAIL_URL.format(room_id=901002)).mock(
            return_value=Response(404, json={"error": "not_found"})
        )

        listings = connector.fetch([sample_search_profile], sample_settings)

    assert len(listings) == 2
    assert search_route.calls[0].request.headers["authorization"] == "Bearer tok_live"
    assert search_route.calls[1].request.url.params["token"] == "cursor_page_2"

    by_id = {item.external_id: item for item in listings}
    assert by_id["901001"].property_type == "room"
    assert by_id["901001"].size_sqm == 15.0
    assert by_id["901001"].has_elevator is True
    assert by_id["901002"].property_type == "1br"
    assert by_id["901002"].is_shared is False
    assert by_id["901002"].size_sqm == 52.0

    # Blocked bootstrap returns [] gracefully
    fresh_connector = BadiConnector()
    with respx.mock(assert_all_called=True) as mock:
        mock.get(_BADI_BOOTSTRAP_URL).mock(
            return_value=Response(403, text="Attention Required! | Cloudflare")
        )
        assert fresh_connector.fetch([sample_search_profile], sample_settings) == []


def test_get_enabled_connectors_includes_badi() -> None:
    connectors = get_enabled_connectors(Settings())
    assert any(isinstance(conn, BadiConnector) for conn in connectors)
    assert "badi" in {conn.name for conn in connectors}

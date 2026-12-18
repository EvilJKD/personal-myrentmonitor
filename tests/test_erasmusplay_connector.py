"""Tests for the Erasmus Play JSON API connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.erasmusplay import (
    ERASMUSPLAY_LIST_API_URL,
    ErasmusPlayConnector,
    _build_query_params,
    parse_erasmusplay_item,
    parse_erasmusplay_response,
)

SAMPLE_PRIVATE_ROOM = {
    "id": 3121792,
    "url": "about:blank",
    "type": "private_room",
    "amount": 845,
    "currency": "EUR",
    "priceperiod": "month",
    "minStayFreq": "month",
    "minStay": 3,
    "maxStay": 11,
    "roomArea": 18,
    "placeArea": 95,
    "bedroomCount": 4,
    "bathroomCount": 2,
    "longitude": -3.7038,
    "latitude": 40.4268,
    "address": "Calle de Fuencarral, 80, ",
    "name": "Chamberí, Madrid",
    "residence": 0,
    "active": 1,
    "maleTenants": 1,
    "femaleTenants": 2,
    "provider": "Spotahome",
    "admin_fee": 250,
    "deposit": 845,
    "all_bills": {
        "water": {"included": True, "value": None},
        "electricity": {"included": True, "value": None},
        "gas": {"included": False, "value": None},
        "internet": {"included": True, "value": None},
    },
    "availability": [
        {"from": "2026-09-01T00:00:00.000Z", "to": "2027-06-30T00:00:00.000Z"},
        {"from": "2026-07-15T00:00:00.000Z", "to": "2026-08-31T00:00:00.000Z"},
    ],
    "descriptions": {
        "text": "Habitación exterior luminosa con ascensor.<br />Muy cerca del metro Tribunal.",
        "translated": 1,
    },
    "features": [
        {"id": 4, "name": "double_bed", "type": 0, "value": 1},
        {"id": 7, "name": "private_bathroom", "type": 0, "value": 1},
        {"id": 6, "name": "balcony", "type": 0, "value": 1},
        {"id": 8, "name": "wardrove", "type": 0, "value": 2},
    ],
    "large_images": [
        "/uploads/3121000/3121792/large/0.webp",
        "https://cdn.example.com/extra.webp",
    ],
    "images": ["/uploads/3121000/3121792/0.webp"],
}

SAMPLE_STUDIO = {
    "id": 900123,
    "url": "https://housinganywhere.com/example",
    "type": "studio",
    "amount": 1050,
    "currency": "EUR",
    "priceperiod": "month",
    "roomArea": None,
    "placeArea": 34,
    "bedroomCount": 0,
    "bathroomCount": 1,
    "longitude": -3.688,
    "latitude": 40.422,
    "address": "Calle de Goya, Salamanca",
    "name": "Calle de Goya, Madrid",
    "active": 1,
    "provider": "Uniplaces",
    "availability": [{"from": "2026-10-01T00:00:00.000Z", "to": "2027-06-30T00:00:00.000Z"}],
    "descriptions": {"text": "Estudio amueblado sin ascensor."},
    "features": [
        {"id": 7, "name": "private_bathroom", "type": 0, "value": 2},
        {"id": 6, "name": "balcony", "type": 0, "value": 0},
    ],
    "images": ["/uploads/900000/900123/0.webp"],
}

SAMPLE_HOUSE_2BR = {
    "id": 771122,
    "type": "house",
    "amount": 1450,
    "currency": "EUR",
    "priceperiod": "month",
    "placeArea": 72,
    "bedroomCount": 2,
    "bathroomCount": 1,
    "longitude": -3.698,
    "latitude": 40.402,
    "address": "Paseo de las Delicias, Arganzuela",
    "name": "Delicias, Madrid",
    "active": 1,
    "descriptions": {"text": "Piso de 2 dormitorios completamente amueblado."},
    "features": [
        {"id": 3, "name": "single_bed", "type": 0, "value": 1},
        {"id": 25, "name": "garden", "type": 1, "value": 1},
    ],
    "large_images": ["/uploads/771000/771122/large/0.webp"],
}

SAMPLE_HOUSE_3BR = {
    "id": 771123,
    "type": "house",
    "amount": 1750,
    "currency": "EUR",
    "priceperiod": "month",
    "bedroomCount": 3,
    "bathroomCount": 2,
    "address": "Calle Entre Arroyos, Moratalaz",
    "name": "Calle Entre Arroyos, Madrid",
    "active": 1,
    "descriptions": {"text": "Piso de 85 m² con ascensor."},
    "features": [],
}

SAMPLE_INACTIVE = {
    "id": 999999,
    "type": "private_room",
    "amount": 600,
    "currency": "EUR",
    "active": 0,
    "address": "Centro, Madrid",
}


def test_parse_erasmusplay_item_private_room_and_features() -> None:
    listing = parse_erasmusplay_item(SAMPLE_PRIVATE_ROOM)
    assert listing is not None
    assert listing.external_id == "3121792"
    assert listing.source == "erasmusplay"
    assert listing.url == "https://erasmusplay.com/es/search/madrid.html?detail=3121792"
    assert listing.title.startswith("Habitación privada en ")
    assert listing.property_type == "room"
    assert listing.is_shared is True
    assert listing.price == 845.0
    assert listing.size_sqm == 18.0
    assert listing.rooms == 4
    assert listing.bathrooms == 2
    assert listing.zone == "Chamberi"
    assert listing.municipality == "Madrid"
    assert listing.address == "Calle de Fuencarral, 80"
    assert listing.available_from == date(2026, 7, 15)
    assert listing.has_private_bathroom is True
    assert listing.has_terrace is True
    assert listing.has_elevator is True
    assert listing.is_furnished is True
    assert listing.max_roommates == 3
    assert listing.image_urls == [
        "https://erasmusplay.com/uploads/3121000/3121792/large/0.webp",
        "https://cdn.example.com/extra.webp",
    ]
    assert "Gastos incluidos: agua, luz, internet; aparte: gas." in listing.description
    assert "Gastos de gestión/agencia: 250 €." in listing.description
    assert "Fianza: 845 €." in listing.description
    assert "Estancia: 3-11 meses." in listing.description
    assert "Proveedor: Spotahome." in listing.description
    assert "<br" not in listing.description


def test_parse_erasmusplay_item_studio_and_houses_and_inactive() -> None:
    studio = parse_erasmusplay_item(SAMPLE_STUDIO)
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.is_shared is False
    assert studio.rooms == 1
    assert studio.size_sqm == 34.0
    assert studio.zone == "Salamanca"
    assert studio.has_private_bathroom is True  # value=2 unknown -> True for entire studio
    assert studio.has_terrace is False  # balcony=0
    assert studio.has_elevator is False  # "sin ascensor"
    assert studio.is_furnished is True  # "amueblado"
    assert studio.image_urls == ["https://erasmusplay.com/uploads/900000/900123/0.webp"]

    house_2br = parse_erasmusplay_item(SAMPLE_HOUSE_2BR)
    assert house_2br is not None
    assert house_2br.property_type == "2br"
    assert house_2br.is_shared is False
    assert house_2br.rooms == 2
    assert house_2br.zone == "Arganzuela"
    assert house_2br.has_terrace is True  # garden=1
    assert house_2br.is_furnished is True  # single_bed=1

    house_3br = parse_erasmusplay_item(SAMPLE_HOUSE_3BR)
    assert house_3br is not None
    assert house_3br.property_type == "other"
    assert house_3br.rooms == 3
    assert house_3br.size_sqm == 85.0
    assert house_3br.zone == "Moratalaz"
    assert house_3br.has_elevator is True

    assert parse_erasmusplay_item(SAMPLE_INACTIVE) is None
    assert parse_erasmusplay_item({"id": 1, "amount": 500, "currency": "USD"}) is None


def test_parse_erasmusplay_response_deduplicates_items() -> None:
    payload = {
        "count": 2,
        "accommodations": [SAMPLE_PRIVATE_ROOM, SAMPLE_PRIVATE_ROOM, SAMPLE_STUDIO],
    }
    listings, total_count = parse_erasmusplay_response(payload)
    assert total_count == 2
    assert [item.external_id for item in listings] == ["3121792", "900123"]


def test_build_query_params_filters_and_municipality_fallback() -> None:
    params_default = _build_query_params([], page=2)
    assert params_default["language"] == "es"
    assert params_default["area"] == "madrid"
    assert params_default["page"] == "2"
    assert params_default["type"] == "private_room,studio,house"
    assert "districts" not in params_default

    profile_mapped = SearchProfile(
        id="p1",
        name="Madrid Centro rooms",
        zones=["Centro", "Chamberí", "Moncloa"],
        property_types=["room", "studio"],
        min_price=500,
        max_price=1100,
        living_arrangement="any",
    )
    params_mapped = _build_query_params([profile_mapped], page=1)
    assert params_mapped["type"] == "private_room,studio"
    assert params_mapped["minPrice"] == "500"
    assert params_mapped["maxPrice"] == "1100"
    assert params_mapped["districts"] == "12,13,20"

    profile_muni = SearchProfile(
        id="p2",
        name="Getafe",
        zones=["Centro", "Getafe"],
        living_arrangement="entire_place",
        max_price=1400,
    )
    params_muni = _build_query_params([profile_muni], page=1)
    assert params_muni["type"] == "studio,house"
    assert "districts" not in params_muni  # Getafe is outside Madrid capital districts
    assert params_muni["maxPrice"] == "1400"


def test_erasmusplay_connector_fetch_pagination_and_errors() -> None:
    connector = ErasmusPlayConnector(max_pages=3)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True

    profile = SearchProfile(
        id="p1",
        name="Madrid",
        property_types=["room", "studio"],
        max_price=1200,
    )

    page1_payload = {
        "count": 100,
        "accommodations": [SAMPLE_PRIVATE_ROOM],
    }
    page2_payload = {
        "count": 100,
        "accommodations": [SAMPLE_STUDIO, SAMPLE_PRIVATE_ROOM],
    }
    page3_payload = {
        "count": 100,
        "accommodations": [],
    }

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(ERASMUSPLAY_LIST_API_URL).mock(
            side_effect=[
                httpx.Response(200, json=page1_payload),
                httpx.Response(200, json=page2_payload),
                httpx.Response(200, json=page3_payload),
            ]
        )
        items = connector.fetch([profile], settings)

    assert route.call_count == 3
    assert [item.external_id for item in items] == ["3121792", "900123"]

    with respx.mock(assert_all_called=True) as mock:
        mock.get(ERASMUSPLAY_LIST_API_URL).mock(
            return_value=httpx.Response(500, text="Internal Server Error")
        )
        err_items = connector.fetch([profile], settings)

    assert err_items == []

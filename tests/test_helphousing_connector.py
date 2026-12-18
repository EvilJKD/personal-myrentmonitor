"""Offline unit tests for the helpHousing JSON search API connector."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    HELPHOUSING_SEARCH_API_URL,
    HelpHousingConnector,
    build_helphousing_search_payload,
    get_enabled_connectors,
    parse_helphousing_item,
    parse_helphousing_response,
)

SAMPLE_HELPHOUSING_ROOM_MADRID = {
    "id": 45210,
    "code": "HM-SOL-45210",
    "name": "Habitación exterior en Malasaña",
    "type": "room",
    "city": "hm-madrid",
    "price_rental": "580",
    "flat_expenses": "0",
    "flat_expenses_description": "-|--|--|-",
    "flat_lat": 40.4258,
    "flat_lon": -3.7045,
    "flat_floor": "3",
    "flat_area": "Malasaña",
    "flat_address": "Calle del Pez 22, Madrid",
    "room_size": "11,76 m2",
    "flat_size": "95",
    "rooms_in_flat": 4,
    "beds_in_room": 1,
    "flat_bathrooms": 2,
    "flat_services": ["Elevator", "Wifi"],
    "room_services": ["Private bathroom", "Furnished", "Terrace"],
    "all_services": [],
    "room_descriptions": {
        "es_ES": "<p>Habitación luminosa de <strong>11,76 m²</strong> en piso compartido.</p>",
        "en_US": "<p>Bright room in shared flat.</p>",
    },
    "flat_descriptions": {
        "es_ES": "<p>Piso reformado junto a Metro Noviciado.</p>",
    },
    "preview_image": "/media/rooms/room 45210.jpg",
    "room_images": [
        "https://cdn.helphousing.com/images/room 1.jpg",
        "/media/rooms/room 45210.jpg",
    ],
    "flat_images": ["https://cdn.helphousing.com/images/flat_living.jpg"],
    "available_date": "2027-01-15",
    "available_now": False,
    "available_item": True,
}

SAMPLE_HELPHOUSING_ROOM_SAME_FLAT = {
    "id": 45211,
    "code": "HM-SOL-45211",
    "name": "Habitación interior en Malasaña",
    "type": "bed",
    "city": "hm-tbt",
    "price_rental": 490.0,
    "flat_expenses": "55",
    "flat_expenses_description": [
        "Gas-|-Gas-|-Gas-|-20",
        "Agua-|-Water-|-Acqua-|-15",
        "Array-|-Array-|-Array-|-",
        "-|--|--|-",
    ],
    "flat_lat": 40.4258,
    "flat_lon": -3.7045,
    "flat_floor": "3",
    "flat_area": "Cuatro Caminos",
    "flat_address": "Calle de Bravo Murillo 120, Madrid",
    "room_size": "8,05",
    "rooms_in_flat": 3,
    "flat_services": [{"name": "Ascensor"}],
    "room_services": [],
    "room_descriptions": {"en_US": "<p>Cozy bed in Cuatro Caminos.</p>"},
    "preview_image": "/media/rooms/bed_45211.jpg",
    "available_date": None,
    "available_now": True,
    "available_item": True,
}

SAMPLE_HELPHOUSING_FLAT = {
    "id": 50001,
    "code": "HM-ARG-50001",
    "name": "Apartamento 1 dormitorio en Delicias",
    "type": "flat",
    "city": "hm-yha",
    "price_rental": "1050",
    "flat_expenses": "",
    "flat_lat": 40.3991,
    "flat_lon": -3.6942,
    "flat_floor": "2",
    "flat_area": "Delicias",
    "flat_address": "Paseo de las Delicias 45, Madrid",
    "flat_size": "48,50 m2",
    "rooms_in_flat": 1,
    "flat_bathrooms": 1,
    "flat_services": ["Elevator", "Furnished", "Balcony"],
    "flat_descriptions": {"es_ES": "<p>Piso completo de 1 dormitorio sin comisiones.</p>"},
    "preview_image": "https://www.helphousing.com/media/flats/50001.jpg",
    "available_date": "2027-02-01",
    "available_item": True,
}


def test_build_helphousing_search_payload_is_lowercase_madrid() -> None:
    payload = build_helphousing_search_payload()
    assert payload == {"city": "madrid"}


def test_parse_helphousing_item_rooms_flat_expenses_barrios_and_fingerprint() -> None:
    room = parse_helphousing_item(SAMPLE_HELPHOUSING_ROOM_MADRID)
    assert room is not None
    assert room.external_id == "45210"
    assert room.source == "helphousing"
    assert room.url == "https://www.helphousing.com/accommodation-in-madrid/rooms/HM-SOL-45210"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.price == 580.0
    assert room.size_sqm == pytest.approx(11.76)
    assert room.rooms == 1
    assert room.bathrooms == 1
    assert room.max_roommates == 4
    assert room.zone == "Centro"
    assert room.municipality == "Madrid"
    assert room.latitude == 40.4258
    assert room.longitude == -3.7045
    assert room.floor == "3"
    assert room.has_elevator is True
    assert room.has_private_bathroom is True
    assert room.has_terrace is True
    assert room.is_furnished is True
    assert room.available_from == date(2027, 1, 15)
    assert "Gastos incluidos (suministros: 0 €/mes)." in room.description
    assert "<strong>" not in room.description
    assert room.image_urls == [
        "https://www.helphousing.com/media/rooms/room%2045210.jpg",
        "https://cdn.helphousing.com/images/room%201.jpg",
        "https://cdn.helphousing.com/images/flat_living.jpg",
    ]

    bed_room = parse_helphousing_item(SAMPLE_HELPHOUSING_ROOM_SAME_FLAT)
    assert bed_room is not None
    assert bed_room.external_id == "45211"
    assert bed_room.property_type == "room"
    assert bed_room.is_shared is True
    assert bed_room.size_sqm == pytest.approx(8.05)
    assert bed_room.zone == "Tetuan"
    assert bed_room.municipality == "Madrid"
    assert bed_room.has_elevator is True
    assert bed_room.max_roommates == 3
    assert bed_room.available_from == date.today()
    assert "Gastos / suministros aparte: 55 €/mes." in bed_room.description
    assert "Gas: 20 €" in bed_room.description
    assert "Agua: 15 €" in bed_room.description
    assert "Array" not in bed_room.description
    assert bed_room.fingerprint != room.fingerprint

    flat = parse_helphousing_item(SAMPLE_HELPHOUSING_FLAT)
    assert flat is not None
    assert flat.property_type == "1br"
    assert flat.is_shared is False
    assert flat.rooms == 1
    assert flat.bathrooms == 1
    assert flat.size_sqm == pytest.approx(48.5)
    assert flat.zone == "Arganzuela"
    assert flat.municipality == "Madrid"
    assert flat.has_elevator is True
    assert flat.has_terrace is True
    assert flat.is_furnished is True
    assert "Gastos incluidos" not in flat.description
    assert "Gastos / suministros aparte" not in flat.description

    # Unrecognized non-empty flat_area falls back to flat_address barrio resolution
    fallback_addr_item = parse_helphousing_item(
        {
            **SAMPLE_HELPHOUSING_ROOM_MADRID,
            "id": 45212,
            "code": "HM-CHA-45212",
            "flat_area": "Alonso Martinez",
            "flat_address": "Calle de Trafalgar 10, Madrid",
        }
    )
    assert fallback_addr_item is not None
    assert fallback_addr_item.zone == "Chamberi"
    assert fallback_addr_item.municipality == "Madrid"


@pytest.mark.parametrize(
    "invalid_item",
    [
        # Non-Madrid cities rejected even if address mentions Madrid
        {
            **SAMPLE_HELPHOUSING_ROOM_MADRID,
            "id": 9001,
            "city": "hb-barcelona",
            "flat_address": "Calle Madrid 10, Barcelona",
        },
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9002, "city": "hv-valencia"},
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9003, "city": "hl-milan"},
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9004, "city": "hf-fir"},
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9005, "city": "dm-demo"},
        # Unavailable item skipped
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9006, "available_item": False},
        # Invalid/missing price skipped
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9007, "price_rental": 0},
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": 9008, "price_rental": "bad"},
        # Missing ID & code skipped
        {**SAMPLE_HELPHOUSING_ROOM_MADRID, "id": None, "code": ""},
    ],
)
def test_parse_helphousing_item_excludes_non_madrid_unavailable_and_invalid(
    invalid_item: dict,
) -> None:
    assert parse_helphousing_item(invalid_item) is None


def test_parse_helphousing_response_deduplicates_and_handles_bad_payload() -> None:
    assert parse_helphousing_response(None) == []
    assert parse_helphousing_response({"results": "bad"}) == []

    payload = {
        "results": [
            SAMPLE_HELPHOUSING_ROOM_MADRID,
            SAMPLE_HELPHOUSING_ROOM_MADRID,  # duplicate ID
            SAMPLE_HELPHOUSING_ROOM_SAME_FLAT,
            {"id": 999, "city": "hb-barcelona", "price_rental": 500},
        ]
    }
    parsed = parse_helphousing_response(payload)
    assert [item.external_id for item in parsed] == ["45210", "45211"]


def test_helphousing_connector_fetch_verifies_payload_filters_and_errors() -> None:
    connector = HelpHousingConnector()
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, HelpHousingConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    profile = SearchProfile(
        id="centro_rooms",
        name="Centro rooms",
        zones=["Centro"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        min_sqm=10,
        living_arrangement="shared",
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
    )

    api_payload = {
        "results": [
            SAMPLE_HELPHOUSING_ROOM_MADRID,
            SAMPLE_HELPHOUSING_ROOM_SAME_FLAT,
            SAMPLE_HELPHOUSING_FLAT,
        ]
    }

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(HELPHOUSING_SEARCH_API_URL).mock(
            return_value=httpx.Response(200, json=api_payload)
        )
        items = connector.fetch([profile], settings)

    assert route.call_count == 1
    assert route.calls[0].request.content == b'{"city":"madrid"}'
    assert [it.external_id for it in items] == ["45210"]

    with respx.mock(assert_all_called=True) as mock:
        mock.post(HELPHOUSING_SEARCH_API_URL).mock(
            return_value=httpx.Response(503, text="Service Unavailable")
        )
        assert connector.fetch([], settings) == []


def test_parse_helphousing_item_live_nested_descriptions_thousands_and_plurals() -> None:
    # Live API nests room_descriptions / flat_descriptions as dicts inside locale keys
    live_nested = {
        "id": 4729,
        "code": "C21_28",
        "name": "Room in Bellas Vistas",
        "type": "room",
        "city": "hm-madrid",
        "price_rental": 720,
        "flat_area": "Bellas Vistas",
        "flat_address": "Carnicer, 21, Madrid",
        "room_size": "",
        "room_descriptions": {
            "es_ES": {"room_description": "<p>Habitación de 9,50 m2 luminosa.</p>"}
        },
        "flat_descriptions": {
            "es_ES": {"flat_description": "<p>Edificio con ascensor.</p>"}
        },
        "available_item": True,
    }
    parsed = parse_helphousing_item(live_nested)
    assert parsed is not None
    assert "9,50 m2" in parsed.description
    assert "Edificio con ascensor" in parsed.description
    assert parsed.size_sqm == pytest.approx(9.5)
    assert parsed.has_elevator is True

    # Spanish thousands formatting & plural services
    flat_thousands = {
        "id": 4730,
        "code": "HM-SOL-4730",
        "name": "Viviendas amuebladas en Sol",
        "type": "flat",
        "city": "hm-madrid",
        "price_rental": "1.150 €",
        "flat_area": "Sol",
        "flat_address": "Calle Mayor 10, Madrid",
        "flat_services": ["Viviendas amuebladas", "Ascensores", "Terrazas"],
        "available_item": True,
    }
    flat_parsed = parse_helphousing_item(flat_thousands)
    assert flat_parsed is not None
    assert flat_parsed.price == 1150.0
    assert flat_parsed.is_furnished is True
    assert flat_parsed.has_elevator is True
    assert flat_parsed.has_terrace is True

    # Negated service must not trigger positive elevator flag
    no_elev = parse_helphousing_item(
        {
            "id": 4731,
            "code": "HM-SOL-4731",
            "name": "Piso en Sol",
            "type": "flat",
            "city": "hm-madrid",
            "price_rental": 950,
            "flat_area": "Sol",
            "room_size": "-5",
            "flat_size": "-5",
            "flat_services": ["Sin ascensor"],
            "available_item": True,
        }
    )
    assert no_elev is not None
    assert no_elev.has_elevator is False
    assert no_elev.size_sqm is None

    # Empty city with non-Madrid address must not leak as Madrid
    non_madrid_empty_city = parse_helphousing_item(
        {
            "id": 4732,
            "code": "BCN-4732",
            "name": "Habitación",
            "type": "room",
            "city": "",
            "price_rental": 550,
            "flat_area": "Eixample",
            "flat_address": "Calle Madrid 10, Barcelona",
            "available_item": True,
        }
    )
    assert non_madrid_empty_city is None

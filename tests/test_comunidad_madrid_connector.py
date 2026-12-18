"""Offline unit tests for the pure JSON Comunidad de Madrid connector."""

from __future__ import annotations

from typing import Any

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import get_enabled_connectors
from myrentmonitor.connectors.comunidad_madrid import (
    COMUNIDAD_MADRID_SEARCH_URL,
    ComunidadMadridConnector,
    enrich_comunidad_madrid_listing_from_node_json,
    parse_comunidad_madrid_ajax_response,
)


def _ajax_payload(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build a realistic `?_wrapper_format=drupal_ajax` command array."""
    return [
        {
            "command": "settings",
            "settings": {
                "facets": {
                    "map": {
                        "id": "facets-map",
                        "results": [e["coords"] for e in entries],
                        "items": {
                            "parent_id": [e["nid"] for e in entries],
                            "price": [e["price"] for e in entries],
                            "characteristic": [e.get("characteristic", "") for e in entries],
                            "address": [e["address"] for e in entries],
                            "path": [e.get("path", "") for e in entries],
                            "type": [e["type"] for e in entries],
                        },
                    }
                }
            },
        },
        {"command": "insert", "data": "<div>ignored</div>"},
    ]


def test_parse_ajax_response_rooms_pisos_and_duplicate_nids() -> None:
    payload = _ajax_payload(
        [
            {
                "nid": "40908",
                "price": "489",
                "type": "Habitación individual (en piso compartido)",
                "address": "C. del Lago Iseo, Vicálvaro, 28032 Madrid, España",
                "characteristic": "Habitación amueblada de 11 ㎡ sin ascensor con escritorio.",
                "path": "https://www.comunidad.madrid/info/docs/2026-11/HABITACION%201.jpg",
                "coords": [40.40194, -3.603195],
            },
            {
                "nid": "40908",
                "price": "530",
                "type": "Habitación individual (en piso compartido)",
                "address": "C. del Lago Iseo, Vicálvaro, 28032 Madrid, España",
                "characteristic": "Habitación exterior de 14 ㎡.",
                "path": "",
                "coords": [40.40194, -3.603195],
            },
            {
                "nid": "47004",
                "price": "1590",
                "type": "Pisos",
                "address": "C. de la Artillería, 6, 28903 Getafe, Madrid, España",
                "characteristic": "Piso de 70 m² con ascensor y terraza.",
                "path": "https://www.comunidad.madrid/info/docs/2026-12/1000148260.jpg",
                "coords": [40.319133, -3.725429],
            },
        ]
    )

    listings = parse_comunidad_madrid_ajax_response(payload)

    assert len(listings) == 3
    room1, room2, piso = listings

    assert room1.external_id == "40908"
    assert room1.source == "comunidad_madrid"
    assert room1.property_type == "room"
    assert room1.is_shared is True
    assert room1.price == 489.0
    assert room1.size_sqm == 11.0
    assert room1.has_elevator is False
    assert room1.is_furnished is True
    assert room1.latitude == 40.40194
    assert room1.longitude == -3.603195
    assert room1.zone == "Vicalvaro"
    assert room1.municipality == "Madrid"
    assert room1.image_urls == [
        "https://www.comunidad.madrid/info/docs/2026-11/HABITACION%201.jpg"
    ]

    assert room2.external_id == "40908_2"
    assert room2.price == 530.0
    assert room2.size_sqm == 14.0
    assert room2.image_urls == []

    assert piso.external_id == "47004"
    assert piso.property_type == "other"
    assert piso.is_shared is False
    assert piso.price == 1590.0
    assert piso.size_sqm == 70.0
    assert piso.has_elevator is True
    assert piso.has_terrace is True
    assert piso.zone == "Getafe"
    assert piso.municipality == "Getafe"


def test_parse_ajax_response_handles_malformed_inputs() -> None:
    assert parse_comunidad_madrid_ajax_response(None) == []
    assert parse_comunidad_madrid_ajax_response({}) == []
    assert parse_comunidad_madrid_ajax_response([{"command": "insert"}]) == []


def test_enrich_listing_from_node_json_preserves_images_and_resolves_rooms() -> None:
    listings = parse_comunidad_madrid_ajax_response(
        _ajax_payload(
            [
                {
                    "nid": "40908",
                    "price": "489",
                    "type": "Habitación individual (en piso compartido)",
                    "address": "C. del Lago Iseo, Vicálvaro, 28032 Madrid, España",
                    "characteristic": "Habitación de 11 ㎡ con baño privado y terraza.",
                    "path": "https://www.comunidad.madrid/info/docs/2026-11/HABITACION%201.jpg",
                    "coords": [40.40194, -3.603195],
                },
                {
                    "nid": "47004",
                    "price": "1050",
                    "type": "Pisos",
                    "address": "C. de la Artillería, 6, 28903 Getafe, Madrid, España",
                    "characteristic": "",
                    "path": "https://www.comunidad.madrid/info/docs/2026-12/1000148260.jpg",
                    "coords": [40.319133, -3.725429],
                },
            ]
        )
    )
    room_raw, piso_raw = listings

    room = enrich_comunidad_madrid_listing_from_node_json(
        room_raw,
        {
            "path": [
                {"alias": "/universidades/alojamiento-estudiantes-universitarios/vivienda/40908"}
            ],
            "field_location": [{"lat": 40.40194, "lon": -3.603195}],
            "field_rooms_numbre": [{"value": 3}],
            "field_house_square_meter": [{"value": 70}],
            "field_elevator": [{"value": False}],
            "field_air_conditioner": [{"value": True}],
            "field_bills": [{"value": "agua"}, {"value": "wifi"}],
            "field_subway": [{"value": "San Cipriano"}],
            "field_train": [{"value": "Puerta de Arganda"}],
            "field_notes": [{"value": "Piso tranquilo y luminoso."}],
            "field_images": [{"target_id": 123, "url": "/info/file/123"}],
        },
    )
    assert (
        room.url
        == "https://www.comunidad.madrid/info/universidades/alojamiento-estudiantes-universitarios/vivienda/40908"
    )
    assert room.property_type == "room"
    assert room.rooms == 1
    assert room.size_sqm == 11.0
    assert room.max_roommates == 3
    assert room.has_private_bathroom is True
    assert room.has_terrace is True
    assert "Habitación de 11" in room.description
    assert "Piso tranquilo y luminoso." in room.description
    assert "Gastos incluidos: agua, wifi." in room.description
    assert "Metro cercano: San Cipriano" in room.description
    assert room.image_urls == [
        "https://www.comunidad.madrid/info/docs/2026-11/HABITACION%201.jpg"
    ]

    piso = enrich_comunidad_madrid_listing_from_node_json(
        piso_raw,
        {
            "path": [
                {"alias": "/info/universidades/alojamiento-estudiantes-universitarios/vivienda/47004"}
            ],
            "field_rooms_numbre": [{"value": 2}],
            "field_house_square_meter": [{"value": 68}],
            "field_elevator": [{"value": True}],
            "field_notes": [{"value": "Piso amueblado con balcón."}],
        },
    )
    assert piso.property_type == "2br"
    assert piso.rooms == 2
    assert piso.size_sqm == 68.0
    assert piso.has_elevator is True
    assert piso.has_terrace is True
    assert piso.is_furnished is True


def test_connector_fetch_single_ajax_call_caches_node_json_and_filters() -> None:
    connector = ComunidadMadridConnector(max_detail_fetches=10)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(
        isinstance(c, ComunidadMadridConnector)
        for c in get_enabled_connectors(settings)
    )

    ajax_data = _ajax_payload(
        [
            {
                "nid": "40908",
                "price": "550",
                "type": "Habitación individual (en piso compartido)",
                "address": "Calle de Alcalá 10, Centro, Madrid",
                "characteristic": "Habitación de 12 ㎡ con ascensor, baño privado y terraza.",
                "path": "https://www.comunidad.madrid/info/docs/a.jpg",
                "coords": [40.42, -3.70],
            },
            {
                "nid": "40908",
                "price": "590",
                "type": "Habitación individual (en piso compartido)",
                "address": "Calle de Alcalá 10, Centro, Madrid",
                "characteristic": "Habitación de 14 ㎡ con ascensor, baño privado y terraza.",
                "path": "https://www.comunidad.madrid/info/docs/b.jpg",
                "coords": [40.42, -3.70],
            },
            {
                "nid": "47004",
                "price": "950",
                "type": "Pisos",
                "address": "C. de la Artillería, 6, 28903 Getafe",
                "characteristic": "Piso de 55 ㎡ con ascensor.",
                "path": "https://www.comunidad.madrid/info/docs/c.jpg",
                "coords": [40.31, -3.72],
            },
            {
                "nid": "99999",
                "price": "980",
                "type": "Habitación individual (en piso compartido)",
                "address": "Calle de Toledo 5, Centro, Madrid",
                "characteristic": "Habitación de 12 ㎡.",
                "path": "",
                "coords": [40.41, -3.71],
            },
        ]
    )

    profile_rooms = SearchProfile(
        id="centro_rooms",
        name="Habitaciones Centro",
        enabled=True,
        zones=["Centro"],
        property_types=["room"],
        min_price=400,
        max_price=650,
        min_sqm=10,
        living_arrangement="shared",
        max_roommates=3,
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
    )
    profile_getafe = SearchProfile(
        id="getafe_2br",
        name="Getafe 2br",
        enabled=True,
        zones=["Getafe"],
        property_types=["1br", "2br"],
        min_price=700,
        max_price=1150,
        min_sqm=45,
        living_arrangement="entire_place",
    )

    with respx.mock(assert_all_called=True) as mock:
        search_route = mock.get(
            COMUNIDAD_MADRID_SEARCH_URL,
            params={"_wrapper_format": "drupal_ajax"},
        ).mock(return_value=httpx.Response(200, json=ajax_data))

        node_40908_route = mock.get(
            "https://www.comunidad.madrid/info/node/40908",
            params={"_format": "json"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "field_rooms_numbre": [{"value": 3}],
                    "field_elevator": [{"value": True}],
                    "field_notes": [{"value": "Habitación amueblada."}],
                },
            )
        )
        node_47004_route = mock.get(
            "https://www.comunidad.madrid/info/node/47004",
            params={"_format": "json"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "field_rooms_numbre": [{"value": 2}],
                    "field_elevator": [{"value": True}],
                    "field_notes": [{"value": "Piso de 2 dormitorios."}],
                },
            )
        )

        results = connector.fetch([profile_rooms, profile_getafe], settings)

    assert search_route.call_count == 1
    assert node_40908_route.call_count == 1
    assert node_47004_route.call_count == 1
    assert len(results) == 3
    assert {r.external_id for r in results} == {"40908", "40908_2", "47004"}


def test_connector_handles_http_error_and_disabled_profiles() -> None:
    connector = ComunidadMadridConnector()
    settings = Settings(_env_file=None)

    disabled = SearchProfile(id="off", name="Off", enabled=False)
    assert connector.fetch([disabled], settings) == []

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            COMUNIDAD_MADRID_SEARCH_URL,
            params={"_wrapper_format": "drupal_ajax"},
        ).mock(return_value=httpx.Response(503, text="Service Unavailable"))
        assert connector.fetch([], settings) == []

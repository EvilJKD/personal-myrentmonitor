"""Tests for the Aluni JSON search API connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.aluni import (
    ALUNI_SEARCH_API_URL,
    AluniConnector,
    build_aluni_search_payload,
    parse_aluni_item,
    parse_aluni_response,
)

SAMPLE_ALUNI_SHARED_ROOM = {
    "id": "271H1",
    "pisoId": 271,
    "precio": 400,
    "fotoPreferida": "B1.webp",
    "fotoPreferidaPlazaDoble": "",
    "valoracionMedia": 4.8,
    "modalidadAlquiler": "compartido",
    "tipoInmueble": "piso",
    "numeroHabitaciones": 3,
    "estanciaMinima": 31,
    "largaEstancia": 1,
    "latitud": 40.40893173,
    "longitud": -3.61271787,
    "codigoPostal": "28032",
    "barrio": "Vicálvaro URJC (Línea: 9)",
    "zona": "Universidad Rey Juan Carlos (Campus Vicálvaro)",
    "internet": 1,
    "wc": 0,
    "aireAcondicionado": 1,
    "terraza": 0,
    "ascensor": 0,
    "fechaLibre": "2027-01-03",
    "urgencia": 100358,
    "lugaresCercanos": [
        {"id": 2322, "medioTransporte": "Metro y tren hasta Vallecas, 30 minutos"}
    ],
}

SAMPLE_ALUNI_STUDIO = {
    "id": "902H1",
    "pisoId": 902,
    "precio": 890,
    "fotoPreferida": "A1.webp",
    "fotoPreferidaPlazaDoble": "",
    "valoracionMedia": 5,
    "modalidadAlquiler": "individual",
    "tipoInmueble": "estudio",
    "numeroHabitaciones": 1,
    "estanciaMinima": 90,
    "largaEstancia": 1,
    "latitud": 40.431,
    "longitud": -3.714,
    "codigoPostal": "28015",
    "barrio": "Moncloa (Línea: 3)",
    "zona": "Ciudad Universitaria",
    "internet": 1,
    "wc": 1,
    "aireAcondicionado": 1,
    "terraza": 1,
    "ascensor": 1,
    "fechaLibre": "2027-02-01",
    "urgencia": 500,
    "lugaresCercanos": [],
}

SAMPLE_ALUNI_SHARED_STUDIO = {
    "id": "1636H1a",
    "pisoId": 1636,
    "precio": 518,
    "fotoPreferida": "K.webp",
    "fotoPreferidaPlazaDoble": "P.webp",
    "modalidadAlquiler": "compartido",
    "tipoInmueble": "estudio",
    "numeroHabitaciones": 2,
    "latitud": 40.4356,
    "longitud": -3.6726,
    "codigoPostal": "28028",
    "barrio": "Diego de León (Línea: 5)",
    "zona": "Salamanca",
    "wc": 1,
    "terraza": 0,
    "ascensor": 1,
    "fechaLibre": "2027-01-15",
    "urgencia": 800,
}

SAMPLE_ALUNI_FAMILY = {
    "id": "512H2",
    "pisoId": 512,
    "precio": 620,
    "fotoPreferida": "C2.webp",
    "modalidadAlquiler": "familia",
    "tipoInmueble": "piso",
    "numeroHabitaciones": 2,
    "barrio": "Chamberí (Línea: 1)",
    "zona": "Chamberí",
    "wc": 1,
    "terraza": 1,
    "ascensor": 1,
    "fechaLibre": "2026-12-28",
    "urgencia": 200,
}


def test_build_aluni_search_payload_dates() -> None:
    payload = build_aluni_search_payload(todas=False, reference_date=date(2026, 12, 18))
    assert payload["ciudad"]["id"] == "1"
    assert payload["ciudad"]["nombre"] == "Madrid"
    assert payload["tipo"] == "habitaciones"
    assert payload["todas"] is False
    assert payload["fechaLlegada"] == "01/01/2027"
    assert payload["fechaSalida"] == "01/07/2027"


def test_parse_aluni_item_room_studio_family_and_invalid() -> None:
    room = parse_aluni_item(SAMPLE_ALUNI_SHARED_ROOM)
    assert room is not None
    assert room.external_id == "271H1"
    assert room.source == "aluni"
    assert room.url == "https://www.aluni.net/es/pisos-estudiantes/alquilar-habitacion/271H1"
    assert room.title == "Habitación en Vicálvaro URJC"
    assert room.property_type == "room"
    assert room.is_shared is True
    assert room.max_roommates == 3
    assert room.price == 400.0
    assert room.zone == "Vicalvaro"
    assert room.municipality == "Madrid"
    assert room.address == "Vicálvaro URJC (28032)"
    assert room.has_private_bathroom is False
    assert room.has_terrace is False
    assert room.has_elevator is False
    assert room.is_furnished is True
    assert room.available_from == date(2027, 1, 3)
    assert room.image_urls == [
        "https://www.aluni.net/uploads/pisos/271/H1/med/B1.webp"
    ]
    assert "Metro y tren hasta Vallecas" in room.description

    studio = parse_aluni_item(SAMPLE_ALUNI_STUDIO)
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.is_shared is False
    assert studio.max_roommates is None
    assert studio.title == "Estudio en Moncloa"
    assert studio.zone == "Moncloa-Aravaca"
    assert studio.has_private_bathroom is True
    assert studio.has_terrace is True
    assert studio.has_elevator is True

    shared_studio = parse_aluni_item(SAMPLE_ALUNI_SHARED_STUDIO)
    assert shared_studio is not None
    assert shared_studio.property_type == "room"
    assert shared_studio.is_shared is True
    assert shared_studio.max_roommates == 2
    assert shared_studio.image_urls == [
        "https://www.aluni.net/uploads/pisos/1636/H1/med/K.webp",
        "https://www.aluni.net/uploads/pisos/1636/H1/med/P.webp",
    ]

    family = parse_aluni_item(SAMPLE_ALUNI_FAMILY)
    assert family is not None
    assert family.title == "Habitación en familia en Chamberí"
    assert family.zone == "Chamberi"

    assert parse_aluni_item({"id": "10H1", "precio": 0}) is None
    assert parse_aluni_item({"precio": 500}) is None


def test_parse_aluni_response_deduplicates_items() -> None:
    payload = {
        "totalHabitaciones": 3,
        "habitaciones": [
            SAMPLE_ALUNI_SHARED_ROOM,
            SAMPLE_ALUNI_SHARED_ROOM,
            SAMPLE_ALUNI_STUDIO,
        ],
    }
    pairs, total = parse_aluni_response(payload)
    assert total == 3
    assert [p[0].external_id for p in pairs] == ["271H1", "902H1"]
    assert pairs[0][1] == 100358


def test_aluni_connector_fetch_filters_sorts_and_handles_errors() -> None:
    connector = AluniConnector(max_items=2)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    profile = SearchProfile(
        id="p1",
        name="Chamberi o Moncloa con terraza y ascensor",
        zones=["Chamberi", "Moncloa"],
        max_price=950,
        private_bathroom_only=True,
        terrace_only=True,
        elevator_only=True,
    )

    api_payload = {
        "totalHabitaciones": 4,
        "habitaciones": [
            SAMPLE_ALUNI_SHARED_ROOM,
            SAMPLE_ALUNI_STUDIO,
            SAMPLE_ALUNI_SHARED_STUDIO,
            SAMPLE_ALUNI_FAMILY,
        ],
    }

    alcala_payload = {
        "totalHabitaciones": 1,
        "habitaciones": [
            {
                "id": "8801H1",
                "pisoId": 8801,
                "precio": 420,
                "fotoPreferida": "A1.webp",
                "modalidadAlquiler": "compartido",
                "tipoInmueble": "piso",
                "numeroHabitaciones": 3,
                "barrio": "Centro",
                "zona": "Universidad de Alcalá",
                "wc": 1,
                "terraza": 1,
                "ascensor": 1,
                "fechaLibre": "2027-01-10",
                "urgencia": 100,
            }
        ],
    }

    with respx.mock(assert_all_called=True) as mock:
        mock.post(ALUNI_SEARCH_API_URL).mock(
            side_effect=[
                httpx.Response(200, json=api_payload),
                httpx.Response(200, json=alcala_payload),
            ]
        )
        items = connector.fetch([profile], settings)

    # Sorted by available_from ascending: family (2026-12-28) then studio (2027-02-01)
    assert [it.external_id for it in items] == ["512H2", "902H1"]

    alcala_profile = SearchProfile(
        id="p_alcala",
        name="Alcala",
        zones=["Alcala de Henares"],
    )
    with respx.mock(assert_all_called=True) as mock:
        mock.post(ALUNI_SEARCH_API_URL).mock(
            side_effect=[
                httpx.Response(200, json=api_payload),
                httpx.Response(200, json=alcala_payload),
            ]
        )
        alcala_items = connector.fetch([alcala_profile], settings)

    assert len(alcala_items) == 1
    assert alcala_items[0].external_id == "8801H1"
    assert alcala_items[0].municipality == "Alcala de Henares"
    assert alcala_items[0].zone == "Alcala de Henares"

    with respx.mock(assert_all_called=True) as mock:
        mock.post(ALUNI_SEARCH_API_URL).mock(
            side_effect=[
                httpx.Response(500, text="Server Error"),
                httpx.Response(500, text="Server Error"),
            ]
        )
        err_items = connector.fetch([], settings)

    assert err_items == []

"""Offline unit tests for the Nestar Homes Next.js Algolia proxy radar connector."""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    NESTAR_FLATS_API_URL,
    NestarHomesConnector,
    build_nestar_listing_url,
    build_nestar_search_payload,
    get_enabled_connectors,
    parse_nestar_hit,
    parse_nestar_response,
)

SAMPLE_NESTAR_HIT_CARABANCHEL_2BR = {
    "objectID": "OBJ-001",
    "codigoUnidadAlquiler": "UA/28025/0102",
    "tipoDeUsoDescription": "Vivienda",
    "ventaAlquiler": "ALQUILER",
    "isDisponible": "X",
    "codigoEstadoOcuacion": "02",
    "estadoDescripcion": "Disponible",
    "codigoProvincia": "28",
    "provincia": "Madrid",
    "ciudad": "Madrid",
    "tipoZona": {"infoAdicional": "PAU de Carabanchel"},
    "hierarchicalZonas": {"lvl2": ["Madrid > Carbanchel"]},
    "STREET": "Calle de la Peseta",
    "houseNumber1": "44",
    "nombreUE": "Residencial Peseta",
    "nombreEdificio": "Bloque B",
    "nombreAmigableUA": "B-P3-A",
    "habitaciones": 2,
    "banos": 2,
    "metrosUtiles": 68.5,
    "metrosComputablesUA": 76.0,
    "importeRecibofinal": 1080.0,
    "importeSinBonificacion": 1150.0,
    "hasAmueblado": "No",
    "hasTerrazas": "Si",
    "hasGaraje": "Si",
    "caracteristicas": [
        {"codigo": "AZ06", "descripcion": "Ascensores"},
        {"codigo": "AV08", "descripcion": "Terraza"},
    ],
    "informacionGeneral": {
        "argumentario": "Vivienda luminosa exterior ## Con plaza de garaje incluida ##"
    },
    "latitud": 40.3692,
    "longitud": -3.7581,
    "fotos": [
        {"url": "https://cdn.nestarhomes.es/img/peseta-1.jpg"},
        {"url": "/img/peseta-2.jpg"},
    ],
}

SAMPLE_NESTAR_HIT_VICALVARO_STUDIO = {
    "objectID": "OBJ-002",
    "codigoUnidadAlquiler": "UA/28032/0201",
    "tipoDeUsoDescription": "Estudio",
    "ventaAlquiler": "ALQ_VENT",
    "isDisponible": "X",
    "codigoEstadoOcupacion": "02",
    "estadoDescripcion": "Disponible",
    "codigoProvincia": "28",
    "provincia": "Madrid",
    "ciudad": "Madrid",
    "tipoZona": {"infoAdicional": "Valdebernardo"},
    "hierarchicalZonas": {"lvl2": "Madrid > Valdebernardo"},
    "STREET": "Bulevar de José Prat",
    "houseNumber1": "10",
    "nombreAmigableUA": "Estudio P1-C",
    "habitaciones": 0,
    "banos": 1,
    "metrosUtiles": 39.0,
    "importeRecibofinal": 875.0,
    "hasAmueblado": "Si",
    "hasTerrazas": "No",
    "caracteristicas": ["AZ06"],
    "latitud": 40.3995,
    "longitud": -3.6214,
    "fotos": [],
}


def test_build_nestar_search_payload_queries_alquiler() -> None:
    payload = build_nestar_search_payload(page=1, hits_per_page=50)
    assert set(payload.keys()) == {"params"}
    qs = parse_qs(payload["params"])
    assert qs["page"] == ["1"]
    assert qs["hitsPerPage"] == ["50"]
    assert "ventaAlquiler:ALQUILER" in qs["filters"][0]
    assert "MED_EST" not in qs["filters"][0]
    assert "VENTA" not in qs["filters"][0]


def test_build_nestar_listing_url_handles_rooms_none_zero_one_two() -> None:
    base = {
        "codigoUnidadAlquiler": "UA/28/01",
        "tipoDeUsoDescription": "Vivienda",
        "STREET": "Calle Mayor",
        "nombreUE": "Residencial Centro",
        "ciudad": "Madrid",
        "tipoZona": {"infoAdicional": "Centro"},
    }

    url_none = build_nestar_listing_url({**base, "habitaciones": None})
    assert "None" not in url_none
    assert url_none == "https://www.nestarhomes.es/vivienda/vivienda-en-calle-mayor-centro-madrid-UA-28-01"

    url_zero = build_nestar_listing_url({**base, "habitaciones": 0})
    assert url_zero == "https://www.nestarhomes.es/vivienda/vivienda-en-calle-mayor-centro-madrid-UA-28-01"

    url_one = build_nestar_listing_url({**base, "habitaciones": 1})
    assert "/vivienda/vivienda-de-1-habitacion-en-calle-mayor-" in url_one

    url_two = build_nestar_listing_url({**base, "habitaciones": 2})
    assert "/vivienda/vivienda-de-2-habitaciones-en-calle-mayor-" in url_two

    assert build_nestar_listing_url({}) == "https://www.nestarhomes.es/alquiler-pisos/viviendas"


def test_parse_nestar_hit_active_typo_zones_and_amenities() -> None:
    carabanchel = parse_nestar_hit(SAMPLE_NESTAR_HIT_CARABANCHEL_2BR)
    assert carabanchel is not None
    assert carabanchel.external_id == "UA/28025/0102"
    assert carabanchel.source == "nestar"
    assert carabanchel.property_type == "2br"
    assert carabanchel.rooms == 2
    assert carabanchel.bathrooms == 2
    assert carabanchel.is_shared is False
    assert carabanchel.has_private_bathroom is True
    assert carabanchel.price == 1080.0
    assert carabanchel.size_sqm == 68.5
    assert carabanchel.floor == "3"
    # Typo "Carbanchel" normalized -> Carabanchel
    assert carabanchel.zone == "Carabanchel"
    assert carabanchel.municipality == "Madrid"
    assert carabanchel.address == "Calle de la Peseta 44"
    assert carabanchel.is_furnished is False
    assert carabanchel.has_terrace is True
    assert carabanchel.has_elevator is True
    assert carabanchel.available_from == date.today()
    assert carabanchel.image_urls == [
        "https://cdn.nestarhomes.es/img/peseta-1.jpg",
        "https://www.nestarhomes.es/img/peseta-2.jpg",
    ]
    assert "##" not in carabanchel.description
    assert "garaje" in carabanchel.description

    studio = parse_nestar_hit(SAMPLE_NESTAR_HIT_VICALVARO_STUDIO)
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.rooms == 0
    assert studio.zone == "Vicalvaro"
    assert studio.municipality == "Madrid"
    assert studio.is_furnished is True
    assert studio.has_terrace is False
    assert studio.has_elevator is True
    assert studio.fingerprint != carabanchel.fingerprint


@pytest.mark.parametrize(
    "excluded_hit",
    [
        # VENTA and MED_EST rejected
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "ventaAlquiler": "VENTA"},
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "ventaAlquiler": "MED_EST"},
        # ALQ_VENT with sale price (> 10000) rejected
        {
            **SAMPLE_NESTAR_HIT_CARABANCHEL_2BR,
            "ventaAlquiler": "ALQ_VENT",
            "importeRecibofinal": 215000.0,
        },
        # Unavailable flags / status
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "isDisponible": "O"},
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "codigoEstadoOcuacion": "03"},
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "estadoDescripcion": "Reservada"},
        {**SAMPLE_NESTAR_HIT_CARABANCHEL_2BR, "estadoDescripcion": "En ocupación"},
        # Non-Madrid province (Sevilla)
        {
            **SAMPLE_NESTAR_HIT_CARABANCHEL_2BR,
            "codigoProvincia": "41",
            "provincia": "Sevilla",
            "ciudad": "Sevilla",
        },
    ],
)
def test_parse_nestar_hit_excludes_non_rental_unavailable_and_sevilla(
    excluded_hit: dict,
) -> None:
    assert parse_nestar_hit(excluded_hit) is None


def test_nestar_connector_fetch_empty_radar_multipage_and_errors() -> None:
    connector = NestarHomesConnector(max_pages=5, hits_per_page=1)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, NestarHomesConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    # Radar mode: 0 hits returns [] cleanly
    with respx.mock(assert_all_called=True) as mock:
        mock.post(NESTAR_FLATS_API_URL).mock(
            return_value=httpx.Response(200, json={"hits": [], "nbHits": 0, "nbPages": 0})
        )
        assert connector.fetch([], settings) == []

    assert parse_nestar_response({"hits": []}) == []
    assert parse_nestar_response(None) == []

    profile = SearchProfile(
        id="vicalvaro_studio",
        name="Vicálvaro studio",
        zones=["Vicalvaro"],
        property_types=["studio"],
        min_price=750,
        max_price=1000,
        elevator_only=True,
        furnished_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(NESTAR_FLATS_API_URL).mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "hits": [SAMPLE_NESTAR_HIT_CARABANCHEL_2BR],
                        "nbPages": 2,
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "hits": [SAMPLE_NESTAR_HIT_VICALVARO_STUDIO],
                        "nbPages": 2,
                    },
                ),
            ]
        )
        items = connector.fetch([profile], settings)

    assert route.call_count == 2
    assert [it.external_id for it in items] == ["UA/28032/0201"]

    with respx.mock(assert_all_called=True) as mock:
        mock.post(NESTAR_FLATS_API_URL).mock(return_value=httpx.Response(503))
        assert connector.fetch([], settings) == []


def test_parse_nestar_hit_live_wrapped_caracteristicas_and_spanish_thousands() -> None:
    hit = {
        "codigoUnidadAlquiler": "UA/28/99",
        "tipoDeUsoDescription": "Vivienda",
        "ventaAlquiler": "ALQUILER",
        "isDisponible": "X",
        "codigoEstadoOcuacion": "02",
        "codigoProvincia": "28",
        "provincia": "Madrid",
        "ciudad": "Madrid",
        "tipoZona": {"infoAdicional": "Chamberí"},
        "habitaciones": "1",
        "banos": "1",
        "metrosUtiles": 50.0,
        "importeRecibofinal": "1.150",
        "caracteristicas": [
            {"Ascensores": {"code": "AZ06", "description": "Ascensores"}},
            {"terrazas": {"code": "AV08", "description": "Terrazas  (SI/en blanco)"}},
        ],
    }
    parsed = parse_nestar_hit(hit)
    assert parsed is not None
    assert parsed.price == 1150.0
    assert parsed.has_elevator is True
    assert parsed.has_terrace is True

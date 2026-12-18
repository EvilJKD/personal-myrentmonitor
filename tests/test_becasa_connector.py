"""Offline unit tests for the Be Casa Apartments WP REST + hiring API connector."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    BECASA_CONTRATACION_URL_TEMPLATE,
    BECASA_SUBVIVIENDA_API_URL,
    BeCasaConnector,
    get_enabled_connectors,
    is_becasa_madrid_zone,
    parse_becasa_contratacion_item,
)

WP_UNIT_ALCOBENDAS_1BR = {
    "id": 7101,
    "slug": "alcobendas-coliving-apartamento-1-dormitorio",
    "lang": "es",
    "link": "https://www.becasaapartments.com/alojamientos/alcobendas/7101/",
    "title": {"rendered": "Apartamento 1 dormitorio"},
}

CONTRATACION_ALCOBENDAS_1BR = {
    "id": 7101,
    "zona": "Madrid",
    "edificio": "Be Casa Alcobendas",
    "title": "Apartamento 1 dormitorio con terraza",
    "slug": "alcobendas-coliving-apartamento-1-dormitorio-terraza",
    "permalink": "https://www.becasaapartments.com/alojamientos/alcobendas/7101/",
    "address": "Avenida de Europa 12",
    "bedrooms": 1,
    "bathrooms": 1,
    "area_m2": "46,5",
    "floor": "4",
    "price_long": "1090",
    "stay_label": "Larga estancia",
    "first_char_label": "Amueblado con cocina equipada",
    "price_label_value": "1.090 €/mes",
    "is_demanded": False,
    "available_from": "2027-01-10",
    "image": "/wp-content/uploads/2026/01/alcobendas-1.jpg",
    "images": [
        "https://www.becasaapartments.com/wp-content/uploads/2026/01/alcobendas-2.jpg"
    ],
}

WP_UNIT_VALDEBEBAS_STUDIO = {
    "id": 7102,
    "slug": "valdebebas-coliving-estudio",
    "lang": "es",
    "link": "https://www.becasaapartments.com/alojamientos/valdebebas/7102/",
    "title": {"rendered": "Estudio"},
}

CONTRATACION_VALDEBEBAS_STUDIO = {
    "id": 7102,
    "zona": "Madrid",
    "edificio": "Be Casa Valdebebas",
    "title": "Estudio exterior",
    "slug": "valdebebas-coliving-estudio",
    "permalink": "https://www.becasaapartments.com/alojamientos/valdebebas/7102/",
    "address": "Avenida Juan Antonio Samaranch 18",
    # Live Be Casa API reports bedrooms=1 on studios
    "bedrooms": 1,
    "bathrooms": 1,
    "area_m2": 34.0,
    "floor": None,
    "price_long": 950.0,
    "stay_label": "Larga estancia",
    "first_char_label": "Amueblado",
    "price_label_value": "950 €/mes",
    "is_demanded": True,
    "image": "https://www.becasaapartments.com/wp-content/uploads/2026/01/valdebebas-studio.jpg",
}

WP_UNIT_BOADILLA_2BR = {
    "id": 7103,
    "slug": "boadilla-apartamento-2-dormitorios",
    "lang": "es",
    "link": "https://www.becasaapartments.com/alojamientos/boadilla/7103/",
    "title": {"rendered": "Apartamento 2 dormitorios"},
}

CONTRATACION_BOADILLA_2BR = {
    "id": 7103,
    "zona": "Madrid",
    "edificio": "Be Casa Boadilla",
    "title": "Apartamento 2 dormitorios con ascensor",
    "slug": "boadilla-apartamento-2-dormitorios",
    "address": "Calle Siglo XXI 4",
    "bedrooms": 2,
    "bathrooms": 2,
    "area_m2": 68.0,
    "floor": None,
    "price_long": 1140.0,
    "stay_label": "Larga estancia",
    "first_char_label": "Sin amueblar",
    "is_demanded": False,
}


def test_is_becasa_madrid_zone() -> None:
    assert is_becasa_madrid_zone({"zona": "Madrid"}) is True
    assert is_becasa_madrid_zone({"zona": " madrid "}) is True
    assert is_becasa_madrid_zone({"zona": "Barcelona"}) is False
    assert is_becasa_madrid_zone({"zona": "Vizcaya"}) is False
    assert is_becasa_madrid_zone({"zona": ""}) is False
    assert is_becasa_madrid_zone({}) is False
    assert is_becasa_madrid_zone(None) is False


def test_parse_becasa_contratacion_item_studio_coliving_slug_zones_and_demanded() -> None:
    ref = date(2026, 12, 18)

    unit_1br = parse_becasa_contratacion_item(
        CONTRATACION_ALCOBENDAS_1BR, wp_item=WP_UNIT_ALCOBENDAS_1BR, ref_date=ref
    )
    assert unit_1br is not None
    assert unit_1br.external_id == "7101"
    assert unit_1br.source == "becasa"
    assert unit_1br.property_type == "1br"
    assert unit_1br.is_shared is False
    assert unit_1br.has_private_bathroom is True
    assert unit_1br.rooms == 1
    assert unit_1br.bathrooms == 1
    assert unit_1br.size_sqm == pytest.approx(46.5)
    assert unit_1br.price == 1090.0
    assert unit_1br.zone == "Alcobendas"
    assert unit_1br.municipality == "Alcobendas"
    assert unit_1br.has_terrace is True
    assert unit_1br.is_furnished is True
    assert unit_1br.available_from == date(2027, 1, 10)
    assert unit_1br.image_urls == [
        "https://www.becasaapartments.com/wp-content/uploads/2026/01/alcobendas-1.jpg",
        "https://www.becasaapartments.com/wp-content/uploads/2026/01/alcobendas-2.jpg",
    ]

    # Studio with bedrooms=1 AND "coliving" in slug must resolve "studio" (never "room")
    studio = parse_becasa_contratacion_item(
        CONTRATACION_VALDEBEBAS_STUDIO, wp_item=WP_UNIT_VALDEBEBAS_STUDIO, ref_date=ref
    )
    assert studio is not None
    assert studio.property_type == "studio"
    assert studio.is_shared is False
    assert studio.rooms == 0
    assert studio.zone == "Hortaleza"
    assert studio.municipality == "Madrid"
    assert studio.available_from == ref
    assert "Alta demanda (muy demandado)." in studio.description

    boadilla = parse_becasa_contratacion_item(
        CONTRATACION_BOADILLA_2BR, wp_item=WP_UNIT_BOADILLA_2BR, ref_date=ref
    )
    assert boadilla is not None
    assert boadilla.property_type == "2br"
    assert boadilla.zone == "Boadilla del Monte"
    assert boadilla.municipality == "Boadilla del Monte"
    assert boadilla.has_elevator is True
    assert boadilla.is_furnished is False
    assert boadilla.fingerprint != studio.fingerprint
    assert boadilla.fingerprint != unit_1br.fingerprint


@pytest.mark.parametrize(
    "bad_payload",
    [
        {**CONTRATACION_ALCOBENDAS_1BR, "zona": "Barcelona"},
        {**CONTRATACION_ALCOBENDAS_1BR, "zona": "Vizcaya"},
        {**CONTRATACION_ALCOBENDAS_1BR, "zona": ""},
        {**CONTRATACION_ALCOBENDAS_1BR, "price_long": None},
        {**CONTRATACION_ALCOBENDAS_1BR, "price_long": 0},
        {**CONTRATACION_ALCOBENDAS_1BR, "id": None},
    ],
)
def test_parse_becasa_contratacion_item_skips_non_madrid_and_missing_price(
    bad_payload: dict,
) -> None:
    assert parse_becasa_contratacion_item(bad_payload) is None


def test_becasa_connector_fetch_pagination_prefilter_and_detail_isolation() -> None:
    connector = BeCasaConnector(max_pages=5, max_detail_fetches=50)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, BeCasaConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    # Page 1 has Madrid + non-Madrid slug + non-ES lang; Page 2 has Boadilla + failing detail
    page1_wp = [
        WP_UNIT_ALCOBENDAS_1BR,
        {"id": 8001, "slug": "sant-cugat-estudio", "lang": "es"},  # pre-filtered by slug
        {"id": 8002, "slug": "valdebebas-en", "lang": "en"},  # pre-filtered by lang
        WP_UNIT_VALDEBEBAS_STUDIO,
    ]
    page2_wp = [
        WP_UNIT_BOADILLA_2BR,
        {"id": 7199, "slug": "rivas-1br", "lang": "es"},  # detail returns 500
    ]

    profile = SearchProfile(
        id="alcobendas_1br",
        name="Alcobendas 1br",
        zones=["Alcobendas"],
        property_types=["1br"],
        min_price=700,
        max_price=1150,
        min_sqm=45,
        terrace_only=True,
        furnished_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            BECASA_SUBVIVIENDA_API_URL,
            params={"per_page": "100", "lang": "es", "page": "1"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=page1_wp,
                headers={"X-WP-TotalPages": "2"},
            )
        )
        mock.get(
            BECASA_SUBVIVIENDA_API_URL,
            params={"per_page": "100", "lang": "es", "page": "2"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=page2_wp,
                headers={"X-WP-TotalPages": "2"},
            )
        )
        mock.get(BECASA_CONTRATACION_URL_TEMPLATE.format(id="7101")).mock(
            return_value=httpx.Response(200, json=CONTRATACION_ALCOBENDAS_1BR)
        )
        mock.get(BECASA_CONTRATACION_URL_TEMPLATE.format(id="7102")).mock(
            return_value=httpx.Response(200, json=CONTRATACION_VALDEBEBAS_STUDIO)
        )
        mock.get(BECASA_CONTRATACION_URL_TEMPLATE.format(id="7103")).mock(
            return_value=httpx.Response(200, json=CONTRATACION_BOADILLA_2BR)
        )
        mock.get(BECASA_CONTRATACION_URL_TEMPLATE.format(id="7199")).mock(
            return_value=httpx.Response(500, text="Detail failure")
        )

        items = connector.fetch([profile], settings)

    assert [it.external_id for it in items] == ["7101"]

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            BECASA_SUBVIVIENDA_API_URL,
            params={"per_page": "100", "lang": "es", "page": "1"},
        ).mock(return_value=httpx.Response(500, text="Server Error"))
        assert connector.fetch([], settings) == []


def test_parse_becasa_contratacion_item_suite_shared_thousands_and_negations() -> None:
    suite_payload = {
        "id": 63605,
        "zona": "Madrid",
        "edificio": "Alcobendas",
        "title": "Suite en apartamento 4 dormitorios con terraza",
        "slug": "alcobendas-suite-en-apartamento-4-dormitorios-con-terraza",
        "address": "Calle de Perdiguera, 1, 28108 Alcobendas, Madrid",
        "bathrooms": 1,
        "bedrooms": 1,
        "area_m2": "85",
        "price_long": 937,
        "stay_label": "Larga estancia",
        "first_char_label": "Terraza privada",
    }
    suite = parse_becasa_contratacion_item(suite_payload)
    assert suite is not None
    assert suite.property_type == "room"
    assert suite.is_shared is True
    assert suite.has_private_bathroom is True
    assert suite.max_roommates == 4

    thousands_and_negated_terrace = parse_becasa_contratacion_item(
        {
            "id": 63606,
            "zona": "Madrid",
            "edificio": "Alcobendas",
            "title": "Estudio sin terraza en edificio con ascensores",
            "slug": "alcobendas-estudio-sin-terraza",
            "bedrooms": 1,
            "price_long": "1.150 €",
        }
    )
    assert thousands_and_negated_terrace is not None
    assert thousands_and_negated_terrace.price == 1150.0
    assert thousands_and_negated_terrace.has_terrace is not True
    assert thousands_and_negated_terrace.has_elevator is True

"""Offline unit tests for the Testa Homes WordPress REST radar connector."""

from __future__ import annotations

import httpx
import pytest
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    TESTA_PROMOS_API_URL,
    get_enabled_connectors,
    parse_testa_promo_item,
    parse_testa_response,
)
from myrentmonitor.connectors import TestaHomesConnector as _TestaHomesConnector

SAMPLE_TESTA_UNAVAILABLE_MADRID = {
    "id": 9101,
    "link": "https://www.testahomes.com/promociones/madrid-valdebebas/",
    "localizaciones": [20, 25],
    "class_list": ["localizaciones-madrid", "localizaciones-madrid-capital"],
    "title": {"rendered": "Valdebebas Residencial"},
    "content": {"rendered": "<p>Viviendas de 2 dormitorios de 75 m² en Valdebebas.</p>"},
    "excerpt": {"rendered": ""},
    "acf": {
        "promo_disponible": False,
        "promo_precio": "1.250",
        "promo_subtitle": "Madrid Capital",
        "promo_localidad": "Madrid",
    },
}

SAMPLE_TESTA_ACTIVE_SS_REYES = {
    "id": 9102,
    "link": "https://www.testahomes.com/promociones/san-sebastian-de-los-reyes-norte/",
    "localizaciones": [20],
    "class_list": [
        "localizaciones-madrid",
        "localizaciones-san-sebastian-de-los-reyes",
    ],
    "title": {"rendered": "Residencial Tempranales"},
    "content": {
        "rendered": (
            "<p>Piso exterior de 2 habitaciones y 2 baños con 72 m 2 en alquiler de larga duración.</p>"
        )
    },
    "excerpt": {"rendered": "<p>Zona tranquila junto a Metro Reyes Católicos.</p>"},
    "yoast_head_json": {
        "og_image": [
            {"url": "https://www.testahomes.com/wp-content/uploads/2026/05/tempranales-1.jpg"},
            {"url": "/wp-content/uploads/2026/05/tempranales-2.jpg"},
        ]
    },
    "acf": {
        "promo_disponible": True,
        "promo_title": "Residencial Tempranales II",
        "promo_subtitle": "Madrid Norte",
        "promo_edificio": "Edificio Tempranales",
        "promo_localidad": "",
        "promo_precio": "1.120,50",
        "promo_amueblada": True,
        "promo_localizacion": {
            "address": "Avenida de España 40, San Sebastián de los Reyes",
            "lat": 40.5561,
            "lng": -3.6274,
        },
        "promo_calidades_new": {
            "calidades_ascensor": True,
            "calidades_terraza": True,
            "calidades_garaje": True,
            "calidades_piscina": False,
        },
    },
}

SAMPLE_TESTA_ACTIVE_VALDEBEBAS_1BR = {
    "id": 9103,
    "link": "https://www.testahomes.com/promociones/valdebebas-1br/",
    "localizaciones": [25],
    "class_list": ["localizaciones-madrid-capital"],
    "title": {"rendered": "Parque Valdebebas"},
    "content": {"rendered": "<p>Apartamento de 1 dormitorio y 1 baño de 52 m².</p>"},
    "excerpt": {"rendered": ""},
    "acf": {
        "promo_disponible": True,
        "promo_title": "Parque Valdebebas",
        "promo_subtitle": "Valdebebas, Madrid",
        "promo_precio": "1.050 €",
        "promo_amueblada": False,
        "promo_localizacion": {
            "address": "Calle de Josefina Aldecoa 22",
            "lat": 40.4875,
            "lng": -3.6112,
        },
        "promo_calidades_new": [{"calidades_ascensor": True}],
    },
}


def test_parse_testa_empty_stock_radar_returns_empty() -> None:
    assert parse_testa_response([SAMPLE_TESTA_UNAVAILABLE_MADRID]) == []
    assert parse_testa_response([]) == []
    assert parse_testa_response(None) == []


def test_parse_testa_active_stock_spanish_price_zones_calidades_and_images() -> None:
    ss_reyes = parse_testa_promo_item(SAMPLE_TESTA_ACTIVE_SS_REYES)
    assert ss_reyes is not None
    assert ss_reyes.external_id == "9102"
    assert ss_reyes.source == "testa"
    assert ss_reyes.title == "Residencial Tempranales · Residencial Tempranales II"
    assert ss_reyes.price == 1120.5
    assert ss_reyes.size_sqm == 72.0
    assert ss_reyes.rooms == 2
    assert ss_reyes.bathrooms == 2
    assert ss_reyes.property_type == "2br"
    assert ss_reyes.is_shared is False
    assert ss_reyes.has_private_bathroom is True
    assert ss_reyes.zone == "San Sebastian de los Reyes"
    assert ss_reyes.municipality == "San Sebastian de los Reyes"
    assert ss_reyes.latitude == 40.5561
    assert ss_reyes.longitude == -3.6274
    assert ss_reyes.is_furnished is True
    assert ss_reyes.has_elevator is True
    assert ss_reyes.has_terrace is True
    assert ss_reyes.image_urls == [
        "https://www.testahomes.com/wp-content/uploads/2026/05/tempranales-1.jpg",
        "https://www.testahomes.com/wp-content/uploads/2026/05/tempranales-2.jpg",
    ]
    assert "Calidades: ascensor, garaje, terraza." in ss_reyes.description

    valdebebas = parse_testa_promo_item(SAMPLE_TESTA_ACTIVE_VALDEBEBAS_1BR)
    assert valdebebas is not None
    assert valdebebas.property_type == "1br"
    assert valdebebas.rooms == 1
    assert valdebebas.price == 1050.0
    assert valdebebas.zone == "Hortaleza"
    assert valdebebas.municipality == "Madrid"
    assert valdebebas.has_elevator is True
    assert valdebebas.is_furnished is False
    assert valdebebas.fingerprint != ss_reyes.fingerprint


@pytest.mark.parametrize(
    "bad_item",
    [
        # Sale price guard (> 10,000 €/mes)
        {
            **SAMPLE_TESTA_ACTIVE_SS_REYES,
            "id": 9901,
            "acf": {
                **SAMPLE_TESTA_ACTIVE_SS_REYES["acf"],
                "promo_precio": "168.000",
            },
        },
        {
            **SAMPLE_TESTA_ACTIVE_SS_REYES,
            "id": 9902,
            "acf": {
                **SAMPLE_TESTA_ACTIVE_SS_REYES["acf"],
                "promo_precio": 442800,
            },
        },
        # Non-Madrid promotion
        {
            **SAMPLE_TESTA_ACTIVE_SS_REYES,
            "id": 9903,
            "localizaciones": [31],
            "class_list": ["localizaciones-malaga"],
            "acf": {
                **SAMPLE_TESTA_ACTIVE_SS_REYES["acf"],
                "promo_subtitle": "Málaga Centro",
            },
        },
        # Unavailable
        SAMPLE_TESTA_UNAVAILABLE_MADRID,
    ],
)
def test_parse_testa_promo_item_guards_sale_prices_and_non_madrid(bad_item: dict) -> None:
    assert parse_testa_promo_item(bad_item) is None


def test_testa_connector_fetch_pagination_radar_and_errors() -> None:
    connector = _TestaHomesConnector(max_pages=5)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, _TestaHomesConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    # Radar mode: all unavailable returns [] cleanly
    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            TESTA_PROMOS_API_URL,
            params={"per_page": "100", "page": "1"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=[SAMPLE_TESTA_UNAVAILABLE_MADRID],
                headers={"X-WP-TotalPages": "1"},
            )
        )
        assert connector.fetch([], settings) == []

    profile = SearchProfile(
        id="ss_reyes_2br",
        name="SS Reyes 2br",
        zones=["San Sebastian de los Reyes"],
        property_types=["2br"],
        min_price=800,
        max_price=1200,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            TESTA_PROMOS_API_URL,
            params={"per_page": "100", "page": "1"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=[SAMPLE_TESTA_UNAVAILABLE_MADRID, SAMPLE_TESTA_ACTIVE_SS_REYES],
                headers={"X-WP-TotalPages": "2"},
            )
        )
        mock.get(
            TESTA_PROMOS_API_URL,
            params={"per_page": "100", "page": "2"},
        ).mock(
            return_value=httpx.Response(
                200,
                json=[SAMPLE_TESTA_ACTIVE_VALDEBEBAS_1BR],
                headers={"X-WP-TotalPages": "2"},
            )
        )
        items = connector.fetch([profile], settings)

    assert [it.external_id for it in items] == ["9102"]

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            TESTA_PROMOS_API_URL,
            params={"per_page": "100", "page": "1"},
        ).mock(return_value=httpx.Response(500))
        assert connector.fetch([], settings) == []


def test_parse_testa_promo_item_sale_fallback_negative_price_street_zone_and_plurals() -> None:
    # 6-digit sale price in content must not be truncated to 5000 €/mes
    sale_fallback = {
        "id": 9951,
        "localizaciones": [20],
        "class_list": ["localizaciones-madrid"],
        "title": {"rendered": "Promo Venta"},
        "content": {"rendered": "<p>Viviendas desde 105.000 €</p>"},
        "acf": {"promo_disponible": True, "promo_precio": "", "promo_subtitle": "Madrid"},
    }
    assert parse_testa_promo_item(sale_fallback) is None

    # Negative price string must not become positive
    negative_price = {
        "id": 9952,
        "localizaciones": [20],
        "class_list": ["localizaciones-madrid"],
        "title": {"rendered": "Promo Negativa"},
        "content": {"rendered": ""},
        "acf": {"promo_disponible": True, "promo_precio": "-500", "promo_subtitle": "Madrid"},
    }
    assert parse_testa_promo_item(negative_price) is None

    # Madrid capital street named "Calle de Pinto" must not hijack municipality to Pinto
    street_named_pinto = {
        "id": 9953,
        "localizaciones": [20, 25],
        "class_list": [
            "localizaciones-madrid",
            "localizaciones-madrid-capital",
            "localizaciones-arganzuela",
        ],
        "title": {"rendered": "Residencial Arganzuela"},
        "content": {"rendered": "<p>Edificio de 1 dormitorio con ascensores.</p>"},
        "acf": {
            "promo_disponible": True,
            "promo_precio": "1.100",
            "promo_subtitle": "Madrid Capital",
            "promo_localidad": "Madrid",
            "promo_localizacion": {"address": "Calle de Pinto 10, Arganzuela, Madrid"},
        },
    }
    parsed = parse_testa_promo_item(street_named_pinto)
    assert parsed is not None
    assert parsed.zone == "Arganzuela"
    assert parsed.municipality == "Madrid"
    assert parsed.has_elevator is True

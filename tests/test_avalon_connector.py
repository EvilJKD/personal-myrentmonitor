"""Offline unit tests for the Avalon (vivetuavalon.com) JSON + HTML connector."""

from __future__ import annotations

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    AVALON_PROMOTIONS_API_URL,
    AvalonConnector,
    enrich_avalon_listing_from_detail_html,
    get_enabled_connectors,
    parse_avalon_promotion,
    parse_avalon_response,
)

SAMPLE_AVALON_PROMO_MADRID = {
    "_id": "promotion_promotionpage__110",
    "_source": {
        "pk": 110,
        "title": "Avalon Valdebebas",
        "state": "Madrid",
        "city": "Madrid (Valdebebas)",
        "muni": "Madrid",
        "address": "Avenida de las Fuerzas Armadas 45",
        "lat": 40.4832,
        "lng": -3.6194,
        "url": "/promociones/avalon-valdebebas/",
        "rental_type": "LAU",
        "is_promotion_available_filter": True,
        "min_price_available": 960,
        "housing_type_filter": ["pisos", "atico"],
        "promotion_features_filter": ["elevator", "pool", "gym", "garage"],
        "discount_message": "1 mes gratis en contratos de larga duración",
        "carousel": [
            {"url": "/media/images/promo_general.jpg", "sf_id": "OTHER"},
            {"url": "/media/images/typ_1d_front.jpg", "sf_id": "SF1D"},
            {"url": "/media/images/typ_2d_living.jpg", "sf_id": "SF2D"},
        ],
        "image_filter": {"url": "/media/images/filter_cover.jpg"},
        "typologies": [
            {
                "sf_id": "SFSTUDIO",
                "rooms": "Studio",
                "availability": 0,
                "min_price_available": 820,
                "url": "/promociones/avalon-valdebebas/studio/",
            },
            {
                "sf_id": "SF1D",
                "rooms": "1D",
                "availability": 3,
                "min_price_available": "960",
                "url": "/promociones/avalon-valdebebas/1d/",
            },
            {
                "sf_id": "SF2D",
                "rooms": "2D",
                "availability": 2,
                "min_price_available": "1.150 €",
                "url": "/promociones/avalon-valdebebas/2d/",
            },
        ],
    },
}

SAMPLE_AVALON_PLANVIVE_ALCOBENDAS = {
    "_id": "planvive_municipality__205",
    "_source": {
        "pk": 205,
        "municipality_name": "Alcobendas",
        "state": "Madrid",
        "muni": "Alcobendas",
        "address": "Calle de la Felicidad 10",
        "latitude": 40.5411,
        "longitude": -3.6352,
        "url": "/plan-vive/alcobendas/",
        "is_promotion_available_filter": True,
        "minimum_price_filter": 840,
        "promotion_features_filter": ["ascensor", "concierge"],
        "typologies": [
            {
                "sf_id": "PVStudio",
                "rooms": "Studio",
                "availability": 1,
                "min_price_available": 840,
                "url": "/plan-vive/alcobendas/estudio/",
            },
            {
                "sf_id": "PV3D",
                "rooms": "3D",
                "availability": 2,
                "min_price_available": 1350,
                "url": "/plan-vive/alcobendas/3d/",
            },
        ],
    },
}

SAMPLE_AVALON_ALOVERA_EXCLUDED = {
    "_id": "promotion_promotionpage__301",
    "_source": {
        "pk": 301,
        "title": "Avalon Alovera",
        "state": "Guadalajara",
        "city": "Alovera",
        "is_promotion_available_filter": True,
        "min_price_available": 750,
        "typologies": [{"sf_id": "ALO1D", "rooms": "1D", "availability": 4}],
    },
}

SAMPLE_AVALON_SOLD_OUT_EXCLUDED = {
    "_id": "promotion_promotionpage__302",
    "_source": {
        "pk": 302,
        "title": "Avalon Arganda",
        "state": "Madrid",
        "city": "Arganda del Rey",
        "is_promotion_available_filter": False,
        "min_price_available": 890,
        "typologies": [{"sf_id": "ARG1D", "rooms": "1D", "availability": 0}],
    },
}

SAMPLE_AVALON_DETAIL_HTML_2D = """
<html>
  <body>
    <main>
      <div class="c-typology__scroll">
        <h2>Tipología 2 dormitorios</h2>
        <p>Renta desde 1.150 € / mes</p>
        <p>Superficie 70m <sup>2</sup></p>
        <p>Vivienda sin amueblar con terraza privada y ascensor.</p>
        <div class="c-accordion">
          <p>Otras tipologías agotadas: 999 € y 120m 2</p>
        </div>
      </div>
      <div class="c-accordion">
        <p>FAQ: 500 € y 25m 2</p>
      </div>
    </main>
  </body>
</html>
"""


def test_parse_avalon_promotion_expands_available_typologies_and_excludes_alovera() -> None:
    listings = parse_avalon_promotion(SAMPLE_AVALON_PROMO_MADRID)
    assert len(listings) == 2

    typ_1d, typ_2d = listings
    assert typ_1d.external_id == "110_SF1D"
    assert typ_1d.source == "avalon"
    assert typ_1d.property_type == "1br"
    assert typ_1d.rooms == 1
    assert typ_1d.is_shared is False
    assert typ_1d.has_private_bathroom is True
    assert typ_1d.price == 960.0
    assert typ_1d.zone == "Hortaleza"
    assert typ_1d.municipality == "Madrid"
    assert typ_1d.has_elevator is True
    assert typ_1d.has_terrace is True
    assert typ_1d.latitude == 40.4832
    assert typ_1d.longitude == -3.6194
    assert typ_1d.url == "https://www.vivetuavalon.com/promociones/avalon-valdebebas/1d/"
    # Prioritized image matching typology sf_id comes first
    assert typ_1d.image_urls[0] == "https://www.vivetuavalon.com/media/images/typ_1d_front.jpg"
    assert "piscina" in typ_1d.description
    assert "gimnasio" in typ_1d.description

    assert typ_2d.external_id == "110_SF2D"
    assert typ_2d.property_type == "2br"
    assert typ_2d.rooms == 2
    assert typ_2d.price == 1150.0
    assert typ_2d.image_urls[0] == "https://www.vivetuavalon.com/media/images/typ_2d_living.jpg"
    assert typ_1d.fingerprint != typ_2d.fingerprint

    # Plan Vive document prefix
    pv_listings = parse_avalon_promotion(SAMPLE_AVALON_PLANVIVE_ALCOBENDAS)
    assert [it.external_id for it in pv_listings] == ["205_PVStudio", "205_PV3D"]
    assert pv_listings[0].property_type == "studio"
    assert pv_listings[0].rooms == 0
    assert pv_listings[0].zone == "Alcobendas"
    assert pv_listings[0].municipality == "Alcobendas"
    assert "Plan Vive" in pv_listings[0].title
    assert pv_listings[1].property_type == "other"
    assert pv_listings[1].rooms == 3

    # Non-Madrid & sold-out excluded
    assert parse_avalon_promotion(SAMPLE_AVALON_ALOVERA_EXCLUDED) == []
    assert parse_avalon_promotion(SAMPLE_AVALON_SOLD_OUT_EXCLUDED) == []


def test_parse_avalon_response_handles_full_payload() -> None:
    payload = {
        "data": [
            SAMPLE_AVALON_PROMO_MADRID,
            SAMPLE_AVALON_PLANVIVE_ALCOBENDAS,
            SAMPLE_AVALON_ALOVERA_EXCLUDED,
            SAMPLE_AVALON_SOLD_OUT_EXCLUDED,
        ]
    }
    parsed = parse_avalon_response(payload)
    assert [it.external_id for it in parsed] == [
        "110_SF1D",
        "110_SF2D",
        "205_PVStudio",
        "205_PV3D",
    ]
    assert parse_avalon_response(None) == []
    assert parse_avalon_response({"data": "bad"}) == []


def test_enrich_avalon_listing_from_detail_html_scopes_typology_scroll() -> None:
    base = parse_avalon_promotion(SAMPLE_AVALON_PROMO_MADRID)[1]  # 2D
    enriched = enrich_avalon_listing_from_detail_html(SAMPLE_AVALON_DETAIL_HTML_2D, base)

    assert enriched.price == 1150.0
    assert enriched.size_sqm == 70.0
    assert enriched.has_elevator is True
    assert enriched.is_furnished is False
    assert enriched.has_terrace is True
    assert "Otras tipologías agotadas" not in enriched.description


def test_avalon_connector_fetch_enrichment_filters_and_errors() -> None:
    connector = AvalonConnector(fetch_details=True, max_detail_fetches=10)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, AvalonConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    profile = SearchProfile(
        id="alcobendas_studio",
        name="Alcobendas studio",
        zones=["Alcobendas"],
        property_types=["studio"],
        min_price=700,
        max_price=1000,
        elevator_only=True,
    )

    detail_studio_html = """
    <main>
      <div class="c-typology__scroll">
        <p>Desde 840 €</p>
        <p>Superficie 38m 2</p>
        <p>Amueblado con ascensor</p>
      </div>
    </main>
    """

    with respx.mock(assert_all_called=True) as mock:
        mock.get(AVALON_PROMOTIONS_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        SAMPLE_AVALON_PROMO_MADRID,
                        SAMPLE_AVALON_PLANVIVE_ALCOBENDAS,
                    ]
                },
            )
        )
        # 110_SF1D detail fails cleanly (404), 110_SF2D succeeds, 205_PVStudio succeeds, 205_PV3D fails
        mock.get("https://www.vivetuavalon.com/promociones/avalon-valdebebas/1d/").mock(
            return_value=httpx.Response(404)
        )
        mock.get("https://www.vivetuavalon.com/promociones/avalon-valdebebas/2d/").mock(
            return_value=httpx.Response(200, text=SAMPLE_AVALON_DETAIL_HTML_2D)
        )
        mock.get("https://www.vivetuavalon.com/plan-vive/alcobendas/estudio/").mock(
            return_value=httpx.Response(200, text=detail_studio_html)
        )
        mock.get("https://www.vivetuavalon.com/plan-vive/alcobendas/3d/").mock(
            return_value=httpx.Response(500)
        )

        items = connector.fetch([profile], settings)

    assert len(items) == 1
    assert items[0].external_id == "205_PVStudio"
    assert items[0].size_sqm == 38.0
    assert items[0].is_furnished is True

    with respx.mock(assert_all_called=True) as mock:
        mock.get(AVALON_PROMOTIONS_API_URL).mock(return_value=httpx.Response(502))
        assert connector.fetch([], settings) == []


def test_parse_avalon_live_wagtail_prefixed_schema_and_geo_guards() -> None:
    live_promo = {
        "_id": "146",
        "_source": {
            "pk": "146",
            "content_type": ["promotion.PromotionPage", "wagtailcore.Page"],
            "title": "Valdebebas",
            "promotion_promotionpage__promotion_state_filter": "Madrid",
            "promotion_promotionpage__promotion_city_filter": "Madrid",
            "promotion_promotionpage__promotion_municipality_filter": "Madrid",
            "promotion_promotionpage__promotion_address_complete_filter": "José Antonio Corrales 2, Madrid 28055, Madrid",
            "promotion_promotionpage__coordenates_filter": {"lat": 40.4852, "lon": -3.6164},
            "promotion_promotionpage__is_promotion_available_filter": True,
            "promotion_promotionpage__min_price_available_filter": 965,
            "promotion_promotionpage__promotion_features_filter": ["elevator"],
            "promotion_promotionpage__url_promotion_filter": "https://www.vivetuavalon.com/elige-tu-avalon/valdebebas/",
            "promotion_promotionpage__images_carousel_filter": [
                {"typology_id": "T1D", "url": "/images/valdebebas-1d.jpg"}
            ],
            "promotion_promotionpage__typology_availability_and_rooms_filter": [
                {
                    "sf_id": "T1D",
                    "rooms": "1D",
                    "availability": 3,
                    "url": "/elige-tu-avalon/valdebebas/1d/",
                }
            ],
        },
    }
    live_planvive = {
        "_id": "262",
        "_source": {
            "pk": "262",
            "content_type": ["planvive.Municipality", "wagtailcore.Page"],
            "title": "Alcorcón",
            "planvive_municipality__promotion_state_filter": "Madrid",
            "planvive_municipality__promotion_city_filter": "Alcorcón",
            "planvive_municipality__promotion_municipality_filter": "Alcorcón",
            "planvive_municipality__promotion_address_complete_filter": "Calle Vicente Ferrer 1, Alcorcón 28921, Madrid",
            "planvive_municipality__coordenates_filter": {"lat": 40.3330, "lon": -3.8280},
            "planvive_municipality__is_plan_vive_filter": True,
            "planvive_municipality__rental_type_filter": "VPPB",
            "planvive_municipality__is_promotion_available_filter": True,
            "planvive_municipality__min_price_available_filter": 438.33,
            "planvive_municipality__url_promotion_filter": "https://www.vivetuavalon.com/plan-vive-home/alcorcon/",
            "planvive_municipality__typology_availability_and_rooms_filter": [
                {"sf_id": "PV3D", "rooms": "3D", "availability": 1}
            ],
        },
    }
    parsed = parse_avalon_response({"data": [live_promo, live_planvive]})
    assert [it.external_id for it in parsed] == ["146_T1D", "262_PV3D"]
    assert parsed[0].zone == "Hortaleza"
    assert parsed[0].municipality == "Madrid"
    assert parsed[0].price == 965.0
    assert parsed[0].latitude == 40.4852
    assert parsed[0].longitude == -3.6164
    assert parsed[0].has_elevator is True
    assert parsed[0].image_urls == ["https://www.vivetuavalon.com/images/valdebebas-1d.jpg"]

    assert parsed[1].zone == "Alcorcon"
    assert parsed[1].municipality == "Alcorcon"
    assert "Plan Vive" in parsed[1].title

    # Madrid promotion on Avenida de Guadalajara must NOT be wrongly excluded
    madrid_guad_street = {
        "_id": "999",
        "_source": {
            "pk": 999,
            "title": "Avalon San Blas",
            "state": "Madrid",
            "city": "Madrid",
            "address": "Avenida de Guadalajara 12, Madrid",
            "is_promotion_available_filter": True,
            "min_price_available": 1050,
            "typologies": [{"sf_id": "G1", "rooms": "1D", "availability": 1}],
        },
    }
    assert len(parse_avalon_promotion(madrid_guad_street)) == 1

    # Non-Madrid city named Salamanca with empty state must NOT leak via MADRID_CAPITAL_DISTRICTS
    non_madrid_salamanca = {
        "_id": "998",
        "_source": {
            "pk": 998,
            "title": "Avalon Salamanca Centro",
            "state": "",
            "city": "Salamanca",
            "muni": "Salamanca",
            "is_promotion_available_filter": True,
            "min_price_available": 800,
            "typologies": [{"sf_id": "S1", "rooms": "1D", "availability": 1}],
        },
    }
    assert parse_avalon_promotion(non_madrid_salamanca) == []


def test_enrich_avalon_listing_from_detail_html_handles_plural_spanish_tokens() -> None:
    base = parse_avalon_promotion(SAMPLE_AVALON_PROMO_MADRID)[0].model_copy(
        update={"has_elevator": None, "has_terrace": None, "is_furnished": None}
    )
    html = """
    <main>
      <div class="c-typology__scroll">
        <p>Viviendas amuebladas con ascensores y terrazas privadas.</p>
      </div>
    </main>
    """
    enriched = enrich_avalon_listing_from_detail_html(html, base)
    assert enriched.is_furnished is True
    assert enriched.has_elevator is True
    assert enriched.has_terrace is True

"""Offline unit tests for the Vivenio multipart search + detail HTML connector."""

from __future__ import annotations

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    VIVENIO_SEARCH_API_URL,
    VivenioConnector,
    build_vivenio_search_form,
    enrich_vivenio_listing_from_detail_html,
    get_enabled_connectors,
    parse_vivenio_search_html,
)

SAMPLE_VIVENIO_SEARCH_HTML = """
<div class="results-grid">
  <div class="miniCard">
    <a href="/edificio/vallecas-ensanche">
      <img src="/resources/promotions/vallecas-card.jpg" />
    </a>
    <span class="miniCard__status">Disponible</span>
    <h3 class="miniCard__title">Vivenio Ensanche de Vallecas</h3>
    <p class="miniCard__locality">Madrid ciudad (Villa de Vallecas)</p>
    <p class="miniCard__price">desde 980€</p>
    <p>Estudios y 1 dormitorio desde 42 m2 con ascensor</p>
  </div>
  <div class="miniCard">
    <a href="/edificio/torrejon-soto">
      <img src="/resources/promotions/torrejon-card.jpg" />
    </a>
    <span class="miniCard__status">Disponible</span>
    <h3 class="miniCard__title">Vivenio Soto del Henares</h3>
    <p class="miniCard__locality">Torrejón de Ardoz (Soto del Henares)</p>
    <p class="miniCard__price">desde 1.050 €</p>
    <p>1 y 2 dormitorios</p>
  </div>
  <div class="miniCard">
    <a href="/edificio/villaverde-residencial">
      <img src="/resources/promotions/villaverde-card.jpg" />
    </a>
    <span class="miniCard__status">Disponible</span>
    <h3 class="miniCard__title">Vivenio Villaverde</h3>
    <p class="miniCard__locality">Madrid ciudad (Villaverde)</p>
    <p class="miniCard__price">desde 920€</p>
    <p>2 y 3 dormitorios de 68 m²</p>
  </div>
  <div class="miniCard">
    <a href="/edificio/getafe-completo">
      <img src="/resources/promotions/getafe-card.jpg" />
    </a>
    <span class="miniCard__status">No disponible</span>
    <h3 class="miniCard__title">Vivenio Getafe</h3>
    <p class="miniCard__locality">Getafe</p>
    <p class="miniCard__price">desde 890€</p>
    <p>1 y 2 dormitorios</p>
  </div>
</div>
"""

SAMPLE_VIVENIO_DETAIL_HTML = """
<html>
  <head>
    <script>
      var mapConfig = { lat: 40.4538, lng: -3.4572 };
    </script>
  </head>
  <body>
    <main>
      <div class="address">Paseo de la Democracia 14, Torrejón de Ardoz</div>
      <div class="infoBlock">Viviendas de 1 dormitorio desde 52 m <sup>2</sup></div>
      <div class="infoBlock">Viviendas de 2 dormitorios desde 74 m² con terraza</div>
      <p>Edificio con ascensor, piscina y cocina amueblada.</p>
      <img src="/resources/promotions/torrejon-gallery-1.jpg" width="800" height="600" />
      <img src="/icons/tiny.png" width="16" height="16" />
    </main>
  </body>
</html>
"""


def test_build_vivenio_search_form_uses_six_none_value_tuples() -> None:
    form = build_vivenio_search_form(id_province="28")
    assert list(form.keys()) == [
        "lang",
        "reduced",
        "idProvince",
        "locality",
        "rooms",
        "maxPrice",
    ]
    assert form == {
        "lang": (None, "es"),
        "reduced": (None, "1"),
        "idProvince": (None, "28"),
        "locality": (None, "all"),
        "rooms": (None, "0"),
        "maxPrice": (None, "all"),
    }


def test_parse_vivenio_search_html_filters_unavailable_and_parses_localities() -> None:
    listings = parse_vivenio_search_html(SAMPLE_VIVENIO_SEARCH_HTML)
    assert [it.external_id for it in listings] == [
        "vallecas-ensanche",
        "torrejon-soto",
        "villaverde-residencial",
    ]

    vallecas, torrejon, villaverde = listings

    assert vallecas.source == "vivenio"
    assert vallecas.url == "https://www.vivenio.com/edificio/vallecas-ensanche"
    assert vallecas.property_type == "studio"
    assert vallecas.rooms == 0
    assert vallecas.price == 980.0
    assert vallecas.size_sqm == 42.0
    assert vallecas.zone == "Puente de Vallecas"
    assert vallecas.municipality == "Madrid"
    assert vallecas.is_shared is False
    assert vallecas.has_private_bathroom is True
    assert vallecas.has_elevator is True
    assert vallecas.image_urls == [
        "https://www.vivenio.com/resources/promotions/vallecas-card.jpg"
    ]

    assert torrejon.property_type == "1br"
    assert torrejon.rooms == 1
    assert torrejon.price == 1050.0
    assert torrejon.size_sqm is None
    assert torrejon.zone == "Torrejon de Ardoz"
    assert torrejon.municipality == "Torrejon de Ardoz"

    assert villaverde.property_type == "2br"
    assert villaverde.rooms == 2
    assert villaverde.price == 920.0
    assert villaverde.size_sqm == 68.0
    assert villaverde.zone == "Villaverde"
    assert villaverde.municipality == "Madrid"

    assert len({vallecas.fingerprint, torrejon.fingerprint, villaverde.fingerprint}) == 3
    assert parse_vivenio_search_html("") == []


def test_enrich_vivenio_listing_from_detail_html_extracts_coords_sqm_and_images() -> None:
    _, torrejon, _ = parse_vivenio_search_html(SAMPLE_VIVENIO_SEARCH_HTML)
    enriched = enrich_vivenio_listing_from_detail_html(
        SAMPLE_VIVENIO_DETAIL_HTML, torrejon
    )

    assert enriched.latitude == 40.4538
    assert enriched.longitude == -3.4572
    assert enriched.size_sqm == 52.0
    assert enriched.address == "Paseo de la Democracia 14, Torrejón de Ardoz"
    assert enriched.has_elevator is True
    assert enriched.has_terrace is True
    assert enriched.is_furnished is True
    assert enriched.image_urls[0] == (
        "https://www.vivenio.com/resources/promotions/torrejon-gallery-1.jpg"
    )
    assert all("tiny.png" not in u for u in enriched.image_urls)


def test_vivenio_connector_fetch_multipart_body_enrichment_and_errors() -> None:
    connector = VivenioConnector(fetch_details=True, max_detail_fetches=10)
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True
    assert any(isinstance(c, VivenioConnector) for c in get_enabled_connectors(settings))

    disabled = SearchProfile(id="off", name="Disabled", enabled=False)
    assert connector.fetch([disabled], settings) == []

    profile = SearchProfile(
        id="torrejon_1br",
        name="Torrejón 1br",
        zones=["Torrejon de Ardoz"],
        property_types=["1br"],
        min_price=800,
        max_price=1200,
        min_sqm=45,
        terrace_only=True,
        elevator_only=True,
        furnished_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        post_route = mock.post(VIVENIO_SEARCH_API_URL).mock(
            return_value=httpx.Response(
                200,
                json={"result": True, "data": SAMPLE_VIVENIO_SEARCH_HTML},
            )
        )
        # vallecas fails detail cleanly; torrejon succeeds; villaverde fails detail
        mock.get("https://www.vivenio.com/edificio/vallecas-ensanche").mock(
            return_value=httpx.Response(500)
        )
        mock.get("https://www.vivenio.com/edificio/torrejon-soto").mock(
            return_value=httpx.Response(200, text=SAMPLE_VIVENIO_DETAIL_HTML)
        )
        mock.get("https://www.vivenio.com/edificio/villaverde-residencial").mock(
            return_value=httpx.Response(404)
        )

        items = connector.fetch([profile], settings)

    assert post_route.call_count == 1
    req_body = post_route.calls[0].request.content
    assert b'name="idProvince"' in req_body
    assert b"28" in req_body
    assert b"filename=" not in req_body

    assert [it.external_id for it in items] == ["torrejon-soto"]
    assert items[0].latitude == 40.4538
    assert items[0].size_sqm == 52.0

    with respx.mock(assert_all_called=True) as mock:
        mock.post(VIVENIO_SEARCH_API_URL).mock(return_value=httpx.Response(500))
        assert connector.fetch([], settings) == []


def test_parse_vivenio_search_html_live_city_zone_promotion_and_non_madrid_filter() -> None:
    live_html = """
    <div class="miniCard">
      <div class="status">Disponible</div>
      <div class="infoCard">
        <div class="state">Madrid</div>
        <div class="promotion">Cerro de Valdecahonde 18 y Talgo 155</div>
        <div class="city">Madrid ciudad</div>
        <div class="zone">(Aravaca)</div>
        <div class="property">
          <span>Viviendas de 1 y 2 dormitorios | desde 53m² | desde 980€</span>
        </div>
        <p>Viviendas amuebladas con ascensores.</p>
        <a class="buttonRectArrow" href="/edificio/valdecahonde-18-talgo-155"></a>
      </div>
    </div>
    <div class="miniCard">
      <div class="status">Disponible</div>
      <div class="infoCard">
        <div class="state">Madrid</div>
        <div class="promotion">Méndez Álvaro 43</div>
        <div class="city">Madrid ciudad</div>
        <div class="zone">(Arganzuela)</div>
        <div class="property">
          <span>Viviendas de 1, 2 y 3 dormitorios | desde 45m² | desde 1.365€</span>
        </div>
        <a class="buttonRectArrow" href="/edificio/mendez-alvaro-43"></a>
      </div>
    </div>
    <div class="miniCard">
      <div class="status">Disponible</div>
      <div class="infoCard">
        <div class="state">Barcelona</div>
        <div class="promotion">Vivenio Sant Cugat</div>
        <div class="city">Sant Cugat</div>
        <div class="zone">(Volpelleres)</div>
        <div class="property">
          <span>Viviendas de 2 dormitorios | desde 65m² | desde 1.100€</span>
        </div>
        <a class="buttonRectArrow" href="/edificio/sant-cugat"></a>
      </div>
    </div>
    """
    listings = parse_vivenio_search_html(live_html)
    assert [it.external_id for it in listings] == [
        "valdecahonde-18-talgo-155",
        "mendez-alvaro-43",
    ]
    aravaca, arganzuela = listings
    assert aravaca.zone == "Moncloa-Aravaca"
    assert aravaca.municipality == "Madrid"
    assert "Cerro de Valdecahonde" in aravaca.title
    assert aravaca.is_furnished is True
    assert aravaca.has_elevator is True

    assert arganzuela.zone == "Arganzuela"
    assert arganzuela.municipality == "Madrid"
    assert arganzuela.price == 1365.0

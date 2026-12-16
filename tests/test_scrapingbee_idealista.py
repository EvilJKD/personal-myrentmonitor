"""Offline unit tests for ScrapingBee Idealista search HTML connector."""

from __future__ import annotations

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import (
    ScrapingBeeIdealistaConnector,
    build_idealista_search_urls,
    get_enabled_connectors,
    parse_idealista_search_html,
)

SAMPLE_IDEALISTA_HTML = """
<html><body>
  <section class="items-container">
    <article class="item" data-element-id="112937303" data-is-professional-ad="false">
      <div class="item-multimedia">
        <img src="https://img3.idealista.com/blur/WEB_LISTING/0/id.pro.es.image.master/11/22/33/112937303_1.jpg" />
      </div>
      <div class="item-info-container">
        <a class="item-link" href="/inmueble/112937303/">
          Piso en calle de Ponzano 45, Chamberí, Madrid
        </a>
        <div class="price-row">
          <span class="item-price">1.050 €/mes</span>
        </div>
        <div class="item-detail-char">
          <span class="item-detail">1 hab.</span>
          <span class="item-detail">48 m²</span>
          <span class="item-detail">Planta 4ª exterior con ascensor</span>
        </div>
        <span class="listing-tags">Terraza</span>
        <div class="item-description">
          <p class="ellipsis">Piso luminoso recién reformado con terraza y baño privado. Larga estancia.</p>
        </div>
      </div>
    </article>

    <article class="item" data-element-id="112937999" data-is-professional-ad="true">
      <div class="item-info-container">
        <a class="item-link" href="/inmueble/112937999/">
          Habitación en piso compartido en Delicias, Arganzuela
        </a>
        <div class="price-row">
          <span class="item-price">540 €/mes</span>
        </div>
        <div class="item-detail-char">
          <span class="item-detail">14 m²</span>
          <span class="item-detail">Planta 2ª interior sin ascensor</span>
        </div>
        <span class="listing-tags">Alquiler de temporada</span>
        <div class="item-description">
          <p class="ellipsis">Habitación amplia compartida con 2 compañeros.</p>
        </div>
      </div>
    </article>
  </section>
</body></html>
"""


def test_parse_idealista_search_html_extracts_selectors_and_attributes() -> None:
    listings = parse_idealista_search_html(SAMPLE_IDEALISTA_HTML)
    assert len(listings) == 2

    flat, room = listings
    assert flat.external_id == "112937303"
    assert flat.source == "scrapingbee_idealista"
    assert flat.url == "https://www.idealista.com/inmueble/112937303/"
    assert flat.price == 1050.0
    assert flat.size_sqm == 48.0
    assert flat.rooms == 1
    assert flat.property_type == "1br"
    assert flat.zone == "Chamberi"
    assert flat.municipality == "Madrid"
    assert flat.floor == "Planta 4ª exterior con ascensor"
    assert flat.has_elevator is True
    assert flat.has_terrace is True
    assert "Particular" in flat.description
    assert len(flat.image_urls) == 1

    assert room.external_id == "112937999"
    assert room.price == 540.0
    assert room.size_sqm == 14.0
    assert room.property_type == "room"
    assert room.zone == "Arganzuela"
    assert room.has_elevator is False
    assert room.is_shared is True
    assert room.max_roommates == 2
    assert "Agencia/Profesional" in room.description


def test_build_idealista_search_urls_respects_types_and_max_pages() -> None:
    room_only = [
        SearchProfile(id="r1", name="Rooms", property_types=["room"]),
    ]
    room_urls = build_idealista_search_urls(room_only, max_pages=5)
    assert len(room_urls) == 1
    assert "/alquiler-habitacion/" in room_urls[0][0]
    assert room_urls[0][2] == "room"

    both_profiles = [
        SearchProfile(id="f1", name="Flats", property_types=["studio", "1br"]),
        SearchProfile(id="r1", name="Rooms", property_types=["room"]),
    ]
    assert len(build_idealista_search_urls(both_profiles, max_pages=1)) == 1
    assert len(build_idealista_search_urls(both_profiles, max_pages=2)) == 2


def test_scrapingbee_idealista_connector_fetch_success_and_http_errors() -> None:
    connector = ScrapingBeeIdealistaConnector()
    settings = Settings(
        _env_file=None,
        scrapingbee_api_key="sb_test_key",
        scrapingbee_max_pages=1,
    )
    profiles = [SearchProfile(id="p1", name="Madrid 1br", property_types=["1br"])]

    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://app.scrapingbee.com/api/v1/").mock(
            return_value=httpx.Response(200, text=SAMPLE_IDEALISTA_HTML)
        )
        items = connector.fetch(profiles, settings)

    assert len(items) == 2
    assert items[0].external_id == "112937303"

    # Graceful empty list on 401/429 without raising
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://app.scrapingbee.com/api/v1/").mock(
            return_value=httpx.Response(429, text="Rate limited")
        )
        blocked_items = connector.fetch(profiles, settings)

    assert blocked_items == []


def test_get_enabled_connectors_registers_scrapingbee_only_when_key_set() -> None:
    disabled_names = [c.name for c in get_enabled_connectors(Settings(_env_file=None))]
    assert "scrapingbee_idealista" not in disabled_names

    enabled_names = [
        c.name
        for c in get_enabled_connectors(
            Settings(_env_file=None, scrapingbee_api_key="sb_live_key")
        )
    ]
    assert "scrapingbee_idealista" in enabled_names

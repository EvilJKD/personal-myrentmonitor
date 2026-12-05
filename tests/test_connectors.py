"""Offline tests for data ingestion connectors and pure HTML/JSON parsers."""

from __future__ import annotations

import pytest

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import normalize_property_type
from myrentmonitor.connectors.direct_scrapers import (
    _is_blocked_response,
    parse_fotocasa_html,
    parse_fotocasa_json,
    parse_pisos_com_html,
)
from myrentmonitor.connectors.email_alerts import (
    parse_alert_email,
    parse_fotocasa_email_html,
    parse_idealista_email_html,
)
from myrentmonitor.connectors.mock_connector import MockMadridConnector


def test_mock_madrid_connector_returns_diverse_listings(
    sample_search_profile: SearchProfile, sample_settings: Settings
) -> None:
    connector = MockMadridConnector()
    assert connector.is_configured(sample_settings) is True

    listings = connector.fetch([sample_search_profile], sample_settings)
    assert len(listings) == 18

    zones = {item.zone for item in listings}
    assert {"Centro", "Chamberi", "Arganzuela", "Tetuan", "Retiro", "Getafe", "Leganes"}.issubset(
        zones
    )

    prop_types = {item.property_type for item in listings}
    assert {"room", "studio", "1br", "2br"}.issubset(prop_types)

    for item in listings:
        assert item.source == "mock_madrid"
        assert item.price > 0
        assert item.url.startswith("https://")
        assert item.latitude is not None
        assert item.longitude is not None


@pytest.mark.parametrize(
    ("text", "rooms", "expected"),
    [
        ("Habitación luminosa en piso compartido", None, "room"),
        ("Alquiler de habitación en Chamberí", 3, "room"),
        ("Room in shared flat near Sol", 1, "room"),
        ("Estudio reformado en Malasaña", None, "studio"),
        ("Loft moderno junto a Cuatro Caminos", 1, "studio"),
        ("Piso exterior en Delicias", 0, "studio"),
        ("Piso exterior en Delicias", 1, "1br"),
        ("Apartamento de 1 dormitorio en Retiro", None, "1br"),
        ("Piso de 2 habitaciones en Getafe", None, "2br"),
        ("Piso luminoso en Pozuelo", 2, "2br"),
        ("Piso familiar de 3 dormitorios", 3, "other"),
        ("Local comercial en planta calle", None, "other"),
    ],
)
def test_normalize_property_type(
    text: str, rooms: int | None, expected: str
) -> None:
    assert normalize_property_type(text, rooms=rooms) == expected


def test_parse_idealista_email_html() -> None:
    sample_html = """
    <html><body>
      <table>
        <tr><td>
          <h3><a href="https://www.idealista.com/inmueble/104567890/?utm_source=alert">
            Piso de 1 habitación en Chamberí con ascensor
          </a></h3>
          <p>1.050 €/mes · 48 m² · 1 hab. · Calle de Luchana, Chamberí</p>
          <a href="https://www.idealista.com/inmueble/104567890/">Ver anuncio</a>
        </td></tr>
        <tr><td>
          <h3><a href="https://www.idealista.com/inmueble/104567891/">
            Habitación luminosa en piso compartido en Malasaña
          </a></h3>
          <p>540 €/mes · 14 m² · Gastos incluidos</p>
        </td></tr>
      </table>
    </body></html>
    """
    listings = parse_idealista_email_html(sample_html)
    assert len(listings) == 2

    first, second = listings
    assert first.external_id == "104567890"
    assert first.source == "email_idealista"
    assert first.url == "https://www.idealista.com/inmueble/104567890/"
    assert first.price == 1050.0
    assert first.size_sqm == 48.0
    assert first.rooms == 1
    assert first.zone == "Chamberi"
    assert first.municipality == "Madrid"
    assert first.property_type == "1br"

    assert second.external_id == "104567891"
    assert second.price == 540.0
    assert second.size_sqm == 14.0
    assert second.zone == "Centro"
    assert second.property_type == "room"


def test_parse_fotocasa_email_html() -> None:
    sample_html = """
    <html><body>
      <div class="alert-card">
        <strong><a href="https://www.fotocasa.es/es/alquiler/vivienda/getafe/182345678/d?utm_medium=email">
          Piso de 2 habitaciones en Getafe Centro
        </a></strong>
        <div>860 €/mes - 70 m2 - 2 dormitorios junto a Cercanías Getafe</div>
      </div>
      <div class="alert-card">
        <strong><a href="https://www.fotocasa.es/es/alquiler/vivienda/madrid/182345679/d">
          Estudio amueblado en Arganzuela
        </a></strong>
        <div>890 €/mes - 35 m² - Reforma reciente</div>
      </div>
    </body></html>
    """
    listings = parse_fotocasa_email_html(sample_html)
    assert len(listings) == 2

    first, second = listings
    assert first.external_id == "182345678"
    assert first.source == "email_fotocasa"
    assert first.url == "https://www.fotocasa.es/es/alquiler/vivienda/getafe/182345678/d"
    assert first.price == 860.0
    assert first.size_sqm == 70.0
    assert first.rooms == 2
    assert first.zone == "Getafe"
    assert first.municipality == "Getafe"
    assert first.property_type == "2br"

    assert second.external_id == "182345679"
    assert second.price == 890.0
    assert second.size_sqm == 35.0
    assert second.zone == "Arganzuela"
    assert second.property_type == "studio"


def test_parse_alert_email_dispatches_by_portal() -> None:
    idealista_html = (
        '<div><a href="https://www.idealista.com/inmueble/77788899/">'
        "Estudio en Tetuán reformado</a> 820 €/mes 36 m²</div>"
    )
    fotocasa_html = (
        '<div><a href="https://www.fotocasa.es/es/alquiler/vivienda/leganes/99887766/d">'
        "Piso de 2 habitaciones en Leganés</a> 850 €/mes 68 m²</div>"
    )

    res_id = parse_alert_email("alertas@idealista.com", "Nuevos anuncios", idealista_html)
    assert len(res_id) == 1
    assert res_id[0].source == "email_idealista"

    res_fc = parse_alert_email("alertas@fotocasa.es", "Tu alerta diaria", fotocasa_html)
    assert len(res_fc) == 1
    assert res_fc[0].source == "email_fotocasa"

    res_other = parse_alert_email("news@example.com", "Newsletter", "<p>Hola</p>")
    assert res_other == []


def test_parse_pisos_com_html() -> None:
    html = """
    <html><body>
      <div class="ad-preview" data-ad-id="55443322">
        <a class="ad-preview__title" href="/alquilar/piso-arganzuela-55443322/">
          Piso en alquiler en Delicias
        </a>
        <span class="ad-preview__subtitle">Arganzuela, Madrid</span>
        <span class="ad-preview__price">920 €/mes</span>
        <p class="ad-preview__description">52 m² · 1 hab. · Luminoso y recién reformado.</p>
      </div>
      <div class="ad-preview" data-ad-id="55443323">
        <a class="ad-preview__title" href="/alquilar/piso-getafe-55443323/">
          Piso de 2 habitaciones en Getafe
        </a>
        <span class="ad-preview__subtitle">Getafe</span>
        <span class="ad-preview__price">810 €/mes</span>
        <p class="ad-preview__description">66 m² · 2 hab. · Junto a Cercanías.</p>
      </div>
    </body></html>
    """
    listings = parse_pisos_com_html(html)
    assert len(listings) == 2

    first, second = listings
    assert first.external_id == "55443322"
    assert first.source == "pisos_com"
    assert first.url == "https://www.pisos.com/alquilar/piso-arganzuela-55443322/"
    assert first.price == 920.0
    assert first.size_sqm == 52.0
    assert first.rooms == 1
    assert first.zone == "Arganzuela"
    assert first.property_type == "1br"

    assert second.external_id == "55443323"
    assert second.zone == "Getafe"
    assert second.municipality == "Getafe"
    assert second.property_type == "2br"


def test_parse_fotocasa_json_and_html_fallback() -> None:
    payload = {
        "realEstates": [
            {
                "id": 190001234,
                "title": "Apartamento en Chamberí",
                "description": "Luminoso piso exterior con ascensor",
                "transactions": [{"value": [1100]}],
                "detail": {"es": "/es/alquiler/vivienda/madrid/190001234/d"},
                "features": [
                    {"key": "surface", "value": [50]},
                    {"key": "rooms", "value": [1]},
                    {"key": "bathrooms", "value": [1]},
                    {"key": "elevator", "value": [1]},
                ],
                "address": {
                    "ubication": "Calle de Ponzano 20",
                    "location": {"level5": "Madrid", "level7": "Chamberí"},
                    "coordinates": {"latitude": 40.4408, "longitude": -3.6991},
                },
            }
        ]
    }
    json_listings = parse_fotocasa_json(payload)
    assert len(json_listings) == 1
    item = json_listings[0]
    assert item.external_id == "190001234"
    assert item.source == "fotocasa_public"
    assert item.url == "https://www.fotocasa.es/es/alquiler/vivienda/madrid/190001234/d"
    assert item.price == 1100.0
    assert item.size_sqm == 50.0
    assert item.rooms == 1
    assert item.has_elevator is True
    assert item.zone == "Chamberi"
    assert item.latitude == pytest.approx(40.4408)
    assert item.property_type == "1br"

    html = """
    <html><body>
      <article class="re-CardPackMinimal">
        <h3><a href="/es/alquiler/vivienda/madrid/190009999/d">Estudio en Retiro</a></h3>
        <span>980 €/mes</span>
        <span>36 m²</span>
      </article>
    </body></html>
    """
    html_listings = parse_fotocasa_html(html)
    assert len(html_listings) == 1
    assert html_listings[0].external_id == "190009999"
    assert html_listings[0].price == 980.0
    assert html_listings[0].zone == "Retiro"
    assert html_listings[0].property_type == "studio"


def test_is_blocked_response_detection() -> None:
    assert _is_blocked_response(403, "Forbidden") is True
    assert _is_blocked_response(429, "Too Many Requests") is True
    assert _is_blocked_response(200, "<html>Just a moment... Cloudflare</html>") is True
    assert _is_blocked_response(200, "<html>Please solve captcha</html>") is True
    assert _is_blocked_response(200, "<html><div class='ad-preview'>900 €</div></html>") is False

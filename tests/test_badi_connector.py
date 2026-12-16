"""Offline unit tests for the Badi connector and Badi email alert parsing."""

from __future__ import annotations

import json

import pytest
import respx
from httpx import Response

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.badi import (
    _BADI_API_URL,
    _BADI_HTML_URL,
    BadiConnector,
    parse_badi_html,
    parse_badi_json,
)
from myrentmonitor.connectors.base import get_enabled_connectors
from myrentmonitor.connectors.email_alerts import (
    parse_alert_email,
    parse_badi_email_html,
)


def test_parse_badi_json() -> None:
    payload = {
        "rooms": [
            {
                "id": 987654,
                "url": "/es/rooms/habitacion-chamberi-987654",
                "title": "Habitación luminosa en Chamberí",
                "description": "Piso compartido tranquilo con baño privado y terraza.",
                "price": {"monthly": 590},
                "size_sqm": 16.5,
                "location": {
                    "latitude": 40.4325,
                    "longitude": -3.7021,
                    "neighborhood": "Chamberí",
                    "city": "Madrid",
                },
                "roommates_count": 3,
                "private_bathroom": True,
                "has_terrace": True,
                "images": [
                    "https://cdn.badi.com/rooms/987654/1.jpg",
                    "/media/987654/2.jpg",
                ],
            },
            {
                "id": 111222,
                "url": "/es/rooms/sin-precio-111222",
                "title": "Habitación sin precio publicado",
            },
            {
                "id": 111223,
                "url": "/es/rooms/precio-cero-111223",
                "title": "Habitación con precio cero",
                "price": 0,
            },
        ]
    }

    listings = parse_badi_json(payload)
    assert len(listings) == 1

    item = listings[0]
    assert item.external_id == "987654"
    assert item.source == "badi"
    assert item.url == "https://badi.com/es/rooms/habitacion-chamberi-987654"
    assert item.price == 590.0
    assert item.size_sqm == 16.5
    assert item.latitude == pytest.approx(40.4325)
    assert item.longitude == pytest.approx(-3.7021)
    assert item.zone == "Chamberi"
    assert item.municipality == "Madrid"
    assert item.property_type == "room"
    assert item.is_shared is True
    assert item.max_roommates == 3
    assert item.has_private_bathroom is True
    assert item.has_terrace is True
    assert item.image_urls == [
        "https://cdn.badi.com/rooms/987654/1.jpg",
        "https://badi.com/media/987654/2.jpg",
    ]


def test_parse_badi_html_next_data_and_card_fallback() -> None:
    next_data = {
        "props": {
            "pageProps": {
                "rooms": [
                    {
                        "id": "555001",
                        "url": "/es/rooms/habitacion-sol-555001",
                        "title": "Habitación exterior en Sol",
                        "description": "Compartir con 2 compañeros, baño privado.",
                        "monthly_price": 620,
                        "sqm": 15,
                        "lat": 40.4169,
                        "lng": -3.7035,
                        "neighborhood": "Sol",
                        "city": "Madrid",
                        "images": ["https://cdn.badi.com/rooms/555001/cover.jpg"],
                    }
                ]
            }
        }
    }
    next_html = (
        "<html><head>"
        f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script>'
        "</head><body></body></html>"
    )

    next_listings = parse_badi_html(next_html)
    assert len(next_listings) == 1
    assert next_listings[0].external_id == "555001"
    assert next_listings[0].source == "badi"
    assert next_listings[0].url == "https://badi.com/es/rooms/habitacion-sol-555001"
    assert next_listings[0].price == 620.0
    assert next_listings[0].size_sqm == 15.0
    assert next_listings[0].zone == "Centro"
    assert next_listings[0].property_type == "room"
    assert next_listings[0].is_shared is True
    assert next_listings[0].max_roommates == 2
    assert next_listings[0].has_private_bathroom is True

    card_html = """
    <html><body>
      <main>
        <article class="room-card">
          <img src="https://cdn.badi.com/rooms/777001/main.jpg" />
          <h3><a href="/es/rooms/habitacion-retiro-777001">Habitación en Retiro con terraza</a></h3>
          <p>540 €/mes · 14 m² · Baño privado · Compartido con 3 compañeros</p>
        </article>
        <article class="room-card">
          <img src="/assets/rooms/777002.jpg" />
          <h3><a href="https://badi.com/es/habitaciones/cuarto-getafe-777002">Habitación en Getafe</a></h3>
          <p>430 €/mes · 12 m² · Amueblada con ascensor</p>
        </article>
        <article class="room-card">
          <h3><a href="/es/rooms/sin-precio-777003">Habitación sin precio</a></h3>
          <p>Consultar disponibilidad</p>
        </article>
      </main>
    </body></html>
    """

    card_listings = parse_badi_html(card_html)
    assert len(card_listings) == 2

    first, second = card_listings
    assert first.external_id == "777001"
    assert first.source == "badi"
    assert first.url == "https://badi.com/es/rooms/habitacion-retiro-777001"
    assert first.price == 540.0
    assert first.size_sqm == 14.0
    assert first.zone == "Retiro"
    assert first.municipality == "Madrid"
    assert first.property_type == "room"
    assert first.is_shared is True
    assert first.max_roommates == 3
    assert first.has_private_bathroom is True
    assert first.has_terrace is True
    assert first.image_urls == ["https://cdn.badi.com/rooms/777001/main.jpg"]

    assert second.external_id == "777002"
    assert second.zone == "Getafe"
    assert second.municipality == "Getafe"
    assert second.price == 430.0
    assert second.size_sqm == 12.0
    assert second.has_elevator is True
    assert second.is_furnished is True
    assert second.image_urls == ["https://badi.com/assets/rooms/777002.jpg"]


def test_parse_badi_email_html_and_dispatch() -> None:
    email_html = """
    <html><body>
      <table>
        <tr><td>
          <img src="https://cdn.badi.com/email/881234.jpg" />
          <h3>Habitación luminosa en Malasaña</h3>
          <p>580 €/mes · 15 m² · Piso de 3 habitaciones con baño privado y terraza</p>
          <a href="https://badi.com/es/rooms/habitacion-malasana-881234?utm_source=alert">
            Ver habitación
          </a>
        </td></tr>
        <tr><td>
          <a href="https://badi.com/es/rooms/habitacion-malasana-881234">Duplicado</a>
          <p>580 €/mes</p>
        </td></tr>
        <tr><td>
          <h3><a href="https://www.badiapp.com/es/habitaciones/cuarto-arganzuela-881235">
            Habitación amplia en Arganzuela
          </a></h3>
          <p>490 €/mes · 12 m²</p>
        </td></tr>
      </table>
    </body></html>
    """

    direct_listings = parse_badi_email_html(email_html)
    assert len(direct_listings) == 2

    first, second = direct_listings
    assert first.external_id == "habitacion-malasana-881234"
    assert first.source == "email_alerts"
    assert first.url == "https://badi.com/es/rooms/habitacion-malasana-881234"
    assert first.title == "Habitación luminosa en Malasaña"
    assert first.property_type == "room"
    assert first.is_shared is True
    assert first.price == 580.0
    assert first.size_sqm == 15.0
    assert first.zone == "Centro"
    assert first.municipality == "Madrid"
    assert first.max_roommates == 3
    assert first.has_private_bathroom is True
    assert first.has_terrace is True
    assert first.image_urls == ["https://cdn.badi.com/email/881234.jpg"]

    assert second.external_id == "cuarto-arganzuela-881235"
    assert second.source == "email_alerts"
    assert second.url == "https://www.badiapp.com/es/habitaciones/cuarto-arganzuela-881235"
    assert second.property_type == "room"
    assert second.is_shared is True
    assert second.price == 490.0
    assert second.size_sqm == 12.0
    assert second.zone == "Arganzuela"

    dispatched_meta = parse_alert_email(
        sender="alerts@badi.com",
        subject="Nuevas habitaciones en Madrid",
        html_body=email_html,
    )
    assert dispatched_meta == direct_listings

    dispatched_body = parse_alert_email(
        sender="notifications@example.com",
        subject="Alerta diaria",
        html_body=email_html,
    )
    assert dispatched_body == direct_listings


def test_badi_connector_fetch_json_html_fallback_and_blocked(
    sample_search_profile: SearchProfile, sample_settings: Settings
) -> None:
    connector = BadiConnector()

    # 1. JSON API endpoint success
    json_payload = {
        "rooms": [
            {
                "id": "901001",
                "url": "/es/rooms/habitacion-chamberi-901001",
                "title": "Habitación soleada en Chamberí",
                "price": 575,
                "size_sqm": 14,
                "lat": 40.433,
                "lng": -3.701,
                "neighborhood": "Chamberí",
                "city": "Madrid",
            }
        ]
    }
    with respx.mock(assert_all_called=True) as mock:
        mock.get(_BADI_API_URL).mock(return_value=Response(200, json=json_payload))
        listings = connector.fetch([sample_search_profile], sample_settings)

    assert len(listings) == 1
    assert listings[0].external_id == "901001"
    assert listings[0].source == "badi"
    assert listings[0].property_type == "room"
    assert listings[0].is_shared is True
    assert listings[0].price == 575.0
    assert listings[0].zone == "Chamberi"

    # 2. 403/Cloudflare on JSON endpoint -> falls back to HTML page success
    fallback_html = """
    <html><body>
      <article>
        <h3><a href="/es/rooms/habitacion-tetuan-901002">Habitación en Tetuán</a></h3>
        <span>510 €/mes</span><span>13 m²</span>
      </article>
    </body></html>
    """
    with respx.mock(assert_all_called=True) as mock:
        mock.get(_BADI_API_URL).mock(
            return_value=Response(403, text="Just a moment... Cloudflare")
        )
        mock.get(_BADI_HTML_URL).mock(return_value=Response(200, text=fallback_html))
        fallback_listings = connector.fetch([sample_search_profile], sample_settings)

    assert len(fallback_listings) == 1
    assert fallback_listings[0].external_id == "901002"
    assert fallback_listings[0].source == "badi"
    assert fallback_listings[0].price == 510.0
    assert fallback_listings[0].zone == "Tetuan"

    # 3. 403/429 on both endpoints -> returns [] gracefully without raising
    with respx.mock(assert_all_called=True) as mock:
        mock.get(_BADI_API_URL).mock(return_value=Response(403, text="Forbidden"))
        mock.get(_BADI_HTML_URL).mock(
            return_value=Response(429, text="Too Many Requests")
        )
        blocked_listings = connector.fetch([sample_search_profile], sample_settings)

    assert blocked_listings == []


def test_get_enabled_connectors_includes_badi() -> None:
    connectors = get_enabled_connectors(Settings())
    assert any(isinstance(conn, BadiConnector) for conn in connectors)
    assert "badi" in {conn.name for conn in connectors}

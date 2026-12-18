"""Offline unit tests for the MadridEasy JSON search & detail enrichment connector."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.base import get_enabled_connectors
from myrentmonitor.connectors.madrideasy import (
    MADRIDEASY_SEARCH_API_URL,
    MadridEasyConnector,
    parse_madrideasy_detail_html,
    parse_madrideasy_search_response,
)


def _make_propcard_html(
    *,
    prop_id: int,
    parent_id: str,
    category: str,
    title: str,
    location: str,
    type_label: str,
    rooms_label: str,
    avail_label: str,
    price_text: str,
    href: str,
    pictures: list[str],
) -> str:
    tracking = json.dumps(
        {
            "item_name": title,
            "item_id": prop_id,
            "currency": "EUR",
            "price": "500.00",
            "item_category": category,
        }
    )
    pics_json = json.dumps(pictures)
    return (
        f'<div class="propcard" data-property-id="{prop_id}" data-parent-id="{parent_id}" '
        f"data-pictures='{pics_json}' data-ecommerce-tracking='{tracking}'>"
        f'<div class="propcard__detail">'
        f'<div class="propcard__title">{title}</div>'
        f'<div class="propcard__location">{location}</div>'
        f'<div class="propcard__typeline">'
        f'<span class="propcard__type">{type_label}</span>'
        f'<span class="propcard__rooms">{rooms_label}</span>'
        f"</div>"
        f'<div class="propcard__availability">{avail_label}</div>'
        f"</div>"
        f'<div class="propcard__price"><strong>{price_text}</strong> / mes</div>'
        f'<a class="stretched-link" href="{href}"></a>'
        f"</div>"
    )


def test_parse_madrideasy_search_response_rooms_and_apartments() -> None:
    room_card_html = _make_propcard_html(
        prop_id=4428,
        parent_id="4421",
        category="RM",
        title="Calle Capellanes, 34, Getafe - Hab. #4 (4428)",
        location="Getafe, Madrid",
        type_label="Habitación",
        rooms_label="",
        avail_label="Disponible <strong>Aug, 1 2027</strong>",
        price_text="450 €",
        href="/es/madrid-espana/habitacion-en-alquiler/calle-capellanes-34-getafe-room-4?item_list_id=search&index=1",
        pictures=[
            "https://madrideasy-public-2026.fsn1.your-objectstorage.com/room1.webp",
            "https://madrideasy-public-2026.fsn1.your-objectstorage.com/room2.webp",
        ],
    )
    room_2_html = _make_propcard_html(
        prop_id=4429,
        parent_id="4421",
        category="RM",
        title="Calle Capellanes, 34, Getafe - Hab. #2 (4429)",
        location="Getafe, Madrid",
        type_label="Habitación",
        rooms_label="",
        avail_label="Disponible",
        price_text="420 €",
        href="/es/madrid-espana/habitacion-en-alquiler/calle-capellanes-34-getafe-room-2?item_list_id=search",
        pictures=["https://madrideasy-public-2026.fsn1.your-objectstorage.com/room3.webp"],
    )
    ap_card_html = _make_propcard_html(
        prop_id=4415,
        parent_id="",
        category="AP",
        title="Calle de Bravo Murillo, 351 (4415)",
        location="Valdeacederas, Tetuán, Madrid",
        type_label="Piso",
        rooms_label="(1 habs - 1 baños)",
        avail_label="Disponible <strong>Nov, 1 2027</strong>",
        price_text="1.250 €",
        href="/es/madrid-espana/piso-en-alquiler/calle-de-bravo-murillo-351?item_list_id=search",
        pictures=["https://madrideasy-public-2026.fsn1.your-objectstorage.com/ap1.webp"],
    )

    payload = {
        "result": 1,
        "msg": "ok",
        "paging": {"page": 1, "count": 624, "nextPage": True},
        "items": [
            [
                {
                    "id": 4428,
                    "parent_id": 4421,
                    "title": "Calle Capellanes, 34, Getafe",
                    "title_es": "Calle Capellanes, 34, Getafe",
                    "room_number": "4",
                    "price": "450.00",
                    "lat": "40.310729",
                    "lng": "-3.726065",
                    "property_card_html": room_card_html,
                },
                {
                    "id": 4429,
                    "parent_id": 4421,
                    "title": "Calle Capellanes, 34, Getafe",
                    "title_es": "Calle Capellanes, 34, Getafe",
                    "room_number": "2",
                    "price": "420.00",
                    "lat": "40.310729",
                    "lng": "-3.726065",
                    "property_card_html": room_2_html,
                },
            ],
            {
                "id": 4415,
                "parent_id": None,
                "title": "Calle de Bravo Murillo, 351",
                "title_es": "Calle de Bravo Murillo, 351",
                "room_number": "",
                "price": "1250.00",
                "lat": "40.4641",
                "lng": "-3.6982",
                "property_card_html": ap_card_html,
            },
        ],
    }

    listings, has_next = parse_madrideasy_search_response(payload)
    assert has_next is True
    assert len(listings) == 3

    rm1, rm2, ap = listings
    assert rm1.external_id == "4428"
    assert rm1.source == "madrideasy"
    assert rm1.url == "https://madrideasy.com/es/madrid-espana/habitacion-en-alquiler/calle-capellanes-34-getafe-room-4"
    assert rm1.property_type == "room"
    assert rm1.is_shared is True
    assert rm1.max_roommates == 2
    assert rm1.price == 450.0
    assert rm1.zone == "Getafe"
    assert rm1.municipality == "Getafe"
    assert rm1.available_from == date(2027, 8, 1)
    assert len(rm1.image_urls) == 2

    assert rm2.available_from == date.today()

    assert ap.external_id == "4415"
    assert ap.property_type == "1br"
    assert ap.is_shared is False
    assert ap.rooms == 1
    assert ap.bathrooms == 1
    assert ap.zone == "Tetuan"
    assert ap.municipality == "Madrid"
    assert ap.has_private_bathroom is True
    assert ap.available_from == date(2027, 11, 1)


def test_parse_madrideasy_detail_html_enriches_filters() -> None:
    base = parse_madrideasy_search_response(
        {
            "paging": {"nextPage": False},
            "items": [
                {
                    "id": 4428,
                    "title_es": "Calle Capellanes, 34, Getafe",
                    "room_number": "4",
                    "price": "450.00",
                    "lat": "40.310729",
                    "lng": "-3.726065",
                    "property_card_html": _make_propcard_html(
                        prop_id=4428,
                        parent_id="4421",
                        category="RM",
                        title="Calle Capellanes, 34, Getafe - Hab. #4",
                        location="Getafe, Madrid",
                        type_label="Habitación",
                        rooms_label="",
                        avail_label="Disponible Aug, 1 2027",
                        price_text="450 €",
                        href="/es/madrid-espana/habitacion-en-alquiler/calle-capellanes-34-getafe-room-4",
                        pictures=["https://madrideasy-public-2026.fsn1.your-objectstorage.com/r.webp"],
                    ),
                }
            ],
        }
    )[0][0]

    detail_html = """
    <html><body>
      <div class="col-sm-12">
        <h3>Resumen de piso</h3>
        <p>Acogedor apartamento de 4 habitaciones (14 m²), completamente equipada con baño privado.</p>
      </div>
      <div class="col-sm-12">
        <h3>Estimado de gastos</h3>
        <p>Los suministros de agua, luz y gas no están incluidos en el precio.</p>
      </div>
      <div class="amenity-item">Silla</div>
      <div class="amenity-item">Escritorio</div>
      <div class="amenity-item">Ropero</div>
      <div class="amenity-item">Terraza</div>
      <div class="amenity-item">Ascensor</div>
      <div class="amenity-item">Baño privado</div>
    </body></html>
    """

    enriched = parse_madrideasy_detail_html(detail_html, base)
    assert enriched.size_sqm == 14.0
    assert enriched.max_roommates == 4
    assert enriched.has_private_bathroom is True
    assert enriched.has_terrace is True
    assert enriched.has_elevator is True
    assert enriched.is_furnished is True
    assert "suministros de agua, luz y gas no están incluidos" in enriched.description.lower()


def test_madrideasy_connector_fetch_pagination_and_detail_fallback(
    sample_search_profile: SearchProfile, sample_settings: Settings
) -> None:
    connector = MadridEasyConnector(max_pages=2, fetch_details=True, max_detail_fetches=5)

    p1 = {
        "paging": {"page": 1, "nextPage": True},
        "items": [
            {
                "id": 1001,
                "title_es": "Calle de Fuencarral, 50",
                "room_number": "1",
                "price": "680.00",
                "lat": "40.424",
                "lng": "-3.701",
                "property_card_html": _make_propcard_html(
                    prop_id=1001,
                    parent_id="1000",
                    category="RM",
                    title="Calle de Fuencarral, 50 - Hab. #1",
                    location="Centro, Madrid",
                    type_label="Habitación",
                    rooms_label="",
                    avail_label="Disponible",
                    price_text="680 €",
                    href="/es/madrid-espana/habitacion-en-alquiler/fuencarral-50-room-1",
                    pictures=["https://madrideasy-public-2026.fsn1.your-objectstorage.com/1001.webp"],
                ),
            }
        ],
    }
    p2 = {
        "paging": {"page": 2, "nextPage": False},
        "items": [
            {
                "id": 1002,
                "title_es": "Calle de Alcalá, 200",
                "room_number": "",
                "price": "1450.00",
                "lat": "40.426",
                "lng": "-3.669",
                "property_card_html": _make_propcard_html(
                    prop_id=1002,
                    parent_id="",
                    category="AP",
                    title="Calle de Alcalá, 200",
                    location="Salamanca, Madrid",
                    type_label="Piso",
                    rooms_label="(2 habs - 1 baños)",
                    avail_label="Disponible Sep, 1 2027",
                    price_text="1.450 €",
                    href="/es/madrid-espana/piso-en-alquiler/alcala-200",
                    pictures=["https://madrideasy-public-2026.fsn1.your-objectstorage.com/1002.webp"],
                ),
            }
        ],
    }

    detail_1001 = (
        '<div class="col-sm-12"><h3>Resumen de piso</h3>'
        "<p>Piso de 3 habitaciones con ascensor y terraza.</p></div>"
        '<div class="amenity-item">Ascensor</div><div class="amenity-item">Terraza</div>'
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(MADRIDEASY_SEARCH_API_URL).mock(
            side_effect=[
                httpx.Response(200, json=p1),
                httpx.Response(200, json=p2),
            ]
        )
        mock.get(
            "https://madrideasy.com/es/madrid-espana/habitacion-en-alquiler/fuencarral-50-room-1"
        ).mock(return_value=httpx.Response(200, text=detail_1001))
        # Detail 500 falls back cleanly to search card
        mock.get(
            "https://madrideasy.com/es/madrid-espana/piso-en-alquiler/alcala-200"
        ).mock(return_value=httpx.Response(500, text="Error"))

        listings = connector.fetch([sample_search_profile], sample_settings)

    assert len(listings) == 2
    by_id = {x.external_id: x for x in listings}
    assert by_id["1001"].property_type == "room"
    assert by_id["1001"].has_elevator is True
    assert by_id["1001"].has_terrace is True
    assert by_id["1001"].max_roommates == 3
    assert by_id["1002"].property_type == "2br"
    assert by_id["1002"].is_shared is False
    assert by_id["1002"].available_from == date(2027, 9, 1)


def test_get_enabled_connectors_includes_madrideasy() -> None:
    connectors = get_enabled_connectors(Settings(_env_file=None))
    assert any(isinstance(conn, MadridEasyConnector) for conn in connectors)
    assert "madrideasy" in {conn.name for conn in connectors}

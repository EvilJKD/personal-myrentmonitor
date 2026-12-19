"""Offline unit tests for Homiii REST JSON connector."""

from __future__ import annotations

from datetime import date

import httpx
import respx

from myrentmonitor.config import Settings
from myrentmonitor.connectors import (
    HomiiiConnector,
    get_enabled_connectors,
    parse_homiii_json,
)
from myrentmonitor.connectors.homiii import HOMIII_API_URL

SAMPLE_HOMIII_PAYLOAD = [
    {
        "id": "868",
        "numero": "001",
        "inmueble_id": "172",
        "suministros": "0.00",
        "descripcion": (
            "<div><strong>Conectividad y transporte público</strong></div>"
            "<ul><li>Metro Retiro a 3 min.</li></ul>"
            "<p>Habitación de 15 m² con baño privado, terraza y ascensor. Piso de 4 habitaciones.</p>"
        ),
        "edificio": "Edificio en calle Lagasca. Habitaciones premium.",
        "municipio": "Madrid",
        "distrito": "Salamanca",
        "precio": "1250.00",
        "proxima_disponibilidad": "2026-12-17",
        "media": [
            {
                "media_url": "https://homiii.com/wp-content/uploads/2025/06/room1.jpg",
                "habitacion_id": "868",
                "format": "image",
            },
            {
                "media_url": "https://homiii.com/wp-content/uploads/2025/06/video.mp4",
                "habitacion_id": "868",
                "format": "video",
            },
        ],
    },
    {
        "id": "901",
        "numero": "004",
        "inmueble_id": "185",
        "suministros": "65.00",
        "descripcion": "<p>Habitación luminosa en Chamberí de 12 m².</p>",
        "edificio": "Calle de Ponzano 40",
        "municipio": "Madrid",
        "distrito": "Chamberí",
        "precio": "690.00",
        "proxima_disponibilidad": "2027-01-01",
        "media": [],
    },
    {
        "id": "902",
        "numero": "002",
        "inmueble_id": "190",
        "suministros": "0.00",
        "descripcion": "<p>Habitación en Majadahonda cerca de Renfe.</p>",
        "edificio": "Coliving Majadahonda",
        "municipio": "Majadahonda",
        "distrito": "",
        "precio": "590.00",
        "proxima_disponibilidad": "2026-12-20",
        "media": [],
    },
    {
        "id": "999",
        "numero": "003",
        "inmueble_id": "199",
        "suministros": "0.00",
        "descripcion": "<p>Sin precio válido</p>",
        "edificio": "Sin precio",
        "municipio": "Madrid",
        "distrito": "Centro",
        "precio": "0.00",
        "media": [],
    },
]


def test_parse_homiii_json_extracts_fields_and_skips_invalid() -> None:
    listings = parse_homiii_json(SAMPLE_HOMIII_PAYLOAD)
    assert len(listings) == 3

    first, second, third = listings
    assert first.external_id == "868"
    assert first.source == "homiii"
    assert first.url == "https://homiii.com/alojamiento/868"
    assert first.title == "Habitación 001 · Edificio en calle Lagasca. Habitaciones premium."
    assert first.price == 1250.0
    assert first.size_sqm == 15.0
    assert first.zone == "Salamanca"
    assert first.municipality == "Madrid"
    assert first.address == "calle Lagasca"
    assert first.property_type == "room"
    assert first.is_shared is True
    assert first.has_private_bathroom is True
    assert first.has_terrace is True
    assert first.has_elevator is True
    assert first.is_furnished is True
    assert first.max_roommates == 4
    assert first.image_urls == ["https://homiii.com/wp-content/uploads/2025/06/room1.jpg"]
    assert first.available_from == date(2026, 12, 17)
    assert "Gastos incluidos" in first.description
    assert "<div>" not in first.description

    assert second.external_id == "901"
    assert second.zone == "Chamberi"
    assert second.municipality == "Madrid"
    assert "Suministros aparte: 65 €/mes." in second.description

    assert third.external_id == "902"
    assert third.zone == "Majadahonda"
    assert third.municipality == "Majadahonda"


def test_homiii_connector_fetch_success_and_error_handling() -> None:
    connector = HomiiiConnector()
    settings = Settings(_env_file=None)
    assert connector.is_configured(settings) is True

    with respx.mock(assert_all_called=True) as mock:
        mock.get(HOMIII_API_URL).mock(
            return_value=httpx.Response(200, json=SAMPLE_HOMIII_PAYLOAD)
        )
        items = connector.fetch([], settings)

    assert len(items) == 3
    assert items[0].external_id == "868"

    with respx.mock(assert_all_called=True) as mock:
        mock.get(HOMIII_API_URL).mock(return_value=httpx.Response(500, text="Server Error"))
        err_items = connector.fetch([], settings)

    assert err_items == []


def test_get_enabled_connectors_registers_all_public_connectors() -> None:
    enabled = get_enabled_connectors(Settings(_env_file=None))
    names = {c.name for c in enabled}
    assert names == {
        "homiii",
        "badi",
        "madrideasy",
        "erasmusplay",
        "aluni",
        "comunidad_madrid",
        "helphousing",
        "becasa",
        "avalon",
        "vivenio",
        "testa",
        "nestar",
        "inlife",
        "live4life",
        "muppy",
        "dflat",
    }

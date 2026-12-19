"""Offline unit tests for the DFLAT Madrid ASP.NET ASMX JSON connector."""

from __future__ import annotations

import json

import httpx
import respx

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors.dflat import (
    DFLAT_CATALOG_API_URL,
    DflatConnector,
    parse_dflat_catalog_response,
    parse_dflat_item,
)


def _sample_catalog_payload() -> dict[str, str]:
    inner = {
        "Catalog": [
            {
                "lodging_id": "1610",
                "lodging_name": "Flat#1721_Retiro",
                "lodging_type": "21",
                "address": "-",
                "zip": "28009",
                "city": "Madrid",
                "region": "Retiro",
                "headline": "Apartamento en Retiro de 1 Dormitorio con terraza #1721",
                "description": "Apartamento amueblado en Retiro",
                "latitude": "40.415",
                "longitude": "-3.675",
                "surface": "45",
                "surface_terrace": "8",
                "number_of_rooms": "1",
                "number_of_bathrooms": "1",
                "minimum_monthly_rate": "1150.00",
                "image_tick": "/imgs/E1610F0x700.jpg",
                "lodging_equipment": {
                    "elevator": True,
                    "terrace": True,
                    "balcony": False,
                    "air_conditioning": True,
                    "free_wifi": True,
                },
            },
            {
                "lodging_id": "2059",
                "lodging_name": "ROOM#2083_SEGOVIA",
                "lodging_type": "89",
                "city": "Segovia",
                "region": "",
                "headline": "Habitación en Segovia",
                "latitude": "40.95",
                "longitude": "-4.11",
                "surface": "20",
                "number_of_rooms": "1",
                "minimum_monthly_rate": "450.00",
                "lodging_equipment": {},
            },
        ]
    }
    return {"d": json.dumps(inner)}


def test_parse_dflat_catalog_filters_non_madrid_and_normalizes() -> None:
    listings = parse_dflat_catalog_response(_sample_catalog_payload())
    assert len(listings) == 1

    flat = listings[0]
    assert flat.external_id == "1610"
    assert flat.source == "dflat"
    assert flat.property_type == "1br"
    assert flat.is_shared is False
    assert flat.price == 1150.0
    assert flat.size_sqm == 45.0
    assert flat.rooms == 1
    assert flat.bathrooms == 1
    assert flat.zone == "Retiro"
    assert flat.municipality == "Madrid"
    assert flat.latitude == 40.415
    assert flat.longitude == -3.675
    assert flat.has_elevator is True
    assert flat.has_terrace is True
    assert flat.is_furnished is True
    assert flat.url == "https://www.dflatmadrid.com/es/alquiler-m1610"
    assert flat.image_urls == ["https://www.dflatmadrid.com/imgs/E1610F0x700.jpg"]

    assert parse_dflat_item({"city": "Segovia", "lodging_id": "1", "minimum_monthly_rate": "500"}) is None


def test_dflat_connector_fetch_filters_and_errors() -> None:
    connector = DflatConnector()
    settings = Settings(_env_file=None)
    profile = SearchProfile(
        id="retiro_1br",
        name="Retiro 1br",
        enabled=True,
        zones=["Retiro"],
        property_types=["studio", "1br"],
        min_price=750,
        max_price=1200,
        min_sqm=30,
        elevator_only=True,
        terrace_only=True,
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.post(DFLAT_CATALOG_API_URL).mock(
            return_value=httpx.Response(200, json=_sample_catalog_payload())
        )
        results = connector.fetch([profile], settings)

    assert len(results) == 1
    assert results[0].external_id == "1610"

    with respx.mock(assert_all_called=True) as mock:
        mock.post(DFLAT_CATALOG_API_URL).mock(return_value=httpx.Response(500))
        assert connector.fetch([], settings) == []
    assert parse_dflat_catalog_response({"d": "not-json"}) == []

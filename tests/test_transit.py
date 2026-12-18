"""Offline tests for geospatial distance, transit scoring, text fallback, and caching."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from myrentmonitor.config import Settings
from myrentmonitor.db import upsert_listing
from myrentmonitor.models import RawListing, TransitCache
from myrentmonitor.transit.overpass import (
    TransitNetworkIndex,
    compact_overpass_network,
    haversine_m,
)
from myrentmonitor.transit.scorer import (
    MADRID_NETWORK_CACHE_KEY,
    assess_listing_transit,
    compute_transit_score,
    extract_transit_from_text,
    load_or_fetch_madrid_transit_index,
)


def test_haversine_m_known_madrid_distances() -> None:
    # Identical point -> 0m
    assert haversine_m(40.4169, -3.7035, 40.4169, -3.7035) == pytest.approx(0.0, abs=1e-6)

    # Puerta del Sol to Atocha (~1.58 km straight line)
    sol_to_atocha = haversine_m(40.4169, -3.7035, 40.4065, -3.6908)
    assert 1450.0 <= sol_to_atocha <= 1700.0

    # Symmetric
    atocha_to_sol = haversine_m(40.4065, -3.6908, 40.4169, -3.7035)
    assert sol_to_atocha == pytest.approx(atocha_to_sol, rel=1e-9)


@pytest.mark.parametrize(
    ("metro_m", "cercanias_m", "bus_300m", "nearest_bus_m", "expected"),
    [
        # Max possible: 50 (metro) + 25 (cercanias) + 15+10 (bus) = 100
        (180.0, 320.0, 5, 90.0, 100),
        # No transit data at all
        (None, None, 0, None, 0),
        # Mid-range metro only (<=500m -> 40)
        (420.0, None, 0, None, 40),
        # Farther metro (<=800m -> 25) + 2 bus stops (11) + nearest bus 200m (7) = 43
        (700.0, None, 2, 200.0, 43),
        # Cercanias close (<=400m -> 25) + 1 bus stop (7) + nearest bus 120m (10) = 42
        (None, 350.0, 1, 120.0, 42),
        # Out-of-range metro & cercanias (>1200m -> 0), bus at 450m (4) = 4
        (1500.0, 1800.0, 0, 450.0, 4),
    ],
)
def test_compute_transit_score(
    metro_m: float | None,
    cercanias_m: float | None,
    bus_300m: int,
    nearest_bus_m: float | None,
    expected: int,
) -> None:
    assert (
        compute_transit_score(
            nearest_metro_m=metro_m,
            nearest_cercanias_m=cercanias_m,
            bus_stops_300m=bus_300m,
            nearest_bus_m=nearest_bus_m,
        )
        == expected
    )


def test_extract_transit_from_text_spanish_cues() -> None:
    text = (
        "Piso luminoso a 3 minutos del metro Pacífico (L1 y L6), "
        "a 6 min de cercanías Méndez Álvaro y parada de autobús EMT en la puerta."
    )
    assessment = extract_transit_from_text(text)

    assert assessment.source == "text_fallback"
    assert assessment.nearest_metro_name == "Pacífico"
    assert assessment.nearest_metro_distance_m == pytest.approx(240.0)
    assert assessment.nearest_metro_lines == "L1, L6"
    assert assessment.nearest_cercanias_name == "Méndez Álvaro"
    assert assessment.nearest_cercanias_distance_m == pytest.approx(480.0)
    assert assessment.bus_stops_within_300m >= 1
    assert assessment.nearest_bus_distance_m == pytest.approx(100.0)
    assert assessment.transit_score >= 80
    assert "Metro Pacífico" in assessment.summary


def test_extract_transit_from_text_without_mentions() -> None:
    assessment = extract_transit_from_text("Piso tranquilo con calefacción individual y terraza.")

    assert assessment.source == "text_fallback"
    assert assessment.transit_score == 0
    assert assessment.nearest_metro_name is None
    assert assessment.nearest_cercanias_name is None
    assert assessment.bus_stops_within_300m == 0


def test_assess_listing_transit_uses_mocked_overpass_and_hits_cache(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing_1, _, _ = upsert_listing(db_session, sample_raw_listing)
    # Second listing in the same 0.001-deg spatial grid cell ("40.400,-3.694")
    second_raw = sample_raw_listing.model_copy(
        update={
            "external_id": "homiii-100002",
            "address": "Paseo de las Delicias 72",
            "latitude": 40.4002,
            "longitude": -3.6938,
        }
    )
    listing_2, _, _ = upsert_listing(db_session, second_raw)
    db_session.commit()

    calls: list[tuple[float, float]] = []
    mock_overpass_payload = {
        "nearest_metro": {"name": "Delicias", "distance_m": 180.0, "lines": "L3"},
        "nearest_cercanias": {"name": "Delicias", "distance_m": 320.0},
        "nearest_metro_name": "Delicias",
        "nearest_metro_distance_m": 180.0,
        "nearest_metro_lines": "L3",
        "nearest_cercanias_name": "Delicias",
        "nearest_cercanias_distance_m": 320.0,
        "bus_stops_within_300m": 4,
        "nearest_bus_distance_m": 95.0,
    }

    def fake_query_nearby_transit(
        lat: float,
        lon: float,
        radius_m: int = 800,
        overpass_url: str = "",
        *,
        user_agent: str = "",
        timeout: float = 20.0,
    ) -> dict[str, object]:
        calls.append((lat, lon))
        return mock_overpass_payload

    monkeypatch.setattr(
        "myrentmonitor.transit.scorer.query_nearby_transit",
        fake_query_nearby_transit,
    )

    # First call: misses cache, queries mocked Overpass, populates TransitCache
    info_1 = assess_listing_transit(db_session, listing_1, sample_settings, use_network=True)
    db_session.commit()

    assert len(calls) == 1
    assert info_1.source == "overpass"
    assert info_1.transit_score == 100
    assert info_1.nearest_metro_name == "Delicias"
    assert info_1.nearest_metro_lines == "L3"
    assert info_1.nearest_cercanias_name == "Delicias"
    assert info_1.bus_stops_within_300m == 4

    cache_row = db_session.get(TransitCache, "40.400,-3.694")
    assert cache_row is not None

    # Second call in the same cell: must hit TransitCache without calling Overpass again
    info_2 = assess_listing_transit(db_session, listing_2, sample_settings, use_network=True)
    db_session.commit()

    assert len(calls) == 1
    assert info_2.source == "cache"
    assert info_2.transit_score == 100
    assert info_2.nearest_metro_name == "Delicias"


def test_assess_listing_transit_offline_fallback(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
) -> None:
    no_coords = sample_raw_listing.model_copy(
        update={
            "external_id": "offline-01",
            "latitude": None,
            "longitude": None,
            "zone": "Chamberi",
        }
    )
    listing, _, _ = upsert_listing(db_session, no_coords)
    db_session.commit()

    info = assess_listing_transit(db_session, listing, sample_settings, use_network=False)
    db_session.commit()

    # Centroid geocoded offline for Chamberi + text fallback used for transit score
    assert listing.latitude == pytest.approx(40.4342)
    assert listing.longitude == pytest.approx(-3.7038)
    assert info.source == "text_fallback"
    assert info.transit_score > 0


def test_regional_transit_index_serves_multiple_zones_in_o1_calls(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_elements = [
        {
            "type": "node",
            "lat": 40.4169,
            "lon": -3.7035,
            "tags": {"station": "subway", "name": "Sol", "line": "1;2;3"},
        },
        {
            "type": "node",
            "lat": 40.4166,
            "lon": -3.7032,
            "tags": {"railway": "station", "network": "Cercanías Madrid", "name": "Sol"},
        },
        {
            "type": "node",
            "lat": 40.4171,
            "lon": -3.7030,
            "tags": {"highway": "bus_stop"},
        },
        {
            "type": "node",
            "lat": 40.4345,
            "lon": -3.7038,
            "tags": {"station": "subway", "name": "Bilbao", "line": "1;4"},
        },
    ]
    network = compact_overpass_network(raw_elements)
    assert len(network["metro"]) == 2
    assert len(network["cercanias"]) == 1
    assert len(network["bus"]) == 1

    fetch_calls = 0

    def fake_fetch_network(*args, **kwargs):
        nonlocal fetch_calls
        fetch_calls += 1
        return network

    monkeypatch.setattr(
        "myrentmonitor.transit.scorer.fetch_madrid_transit_network",
        fake_fetch_network,
    )

    # First load downloads once and caches in TransitCache
    idx1 = load_or_fetch_madrid_transit_index(db_session, sample_settings, use_network=True)
    db_session.commit()
    assert idx1 is not None
    assert idx1.freshly_fetched is True
    assert fetch_calls == 1
    assert db_session.get(TransitCache, MADRID_NETWORK_CACHE_KEY) is not None

    # Second load hits DB cache with 0 HTTP calls
    idx2 = load_or_fetch_madrid_transit_index(db_session, sample_settings, use_network=True)
    assert idx2 is not None
    assert idx2.freshly_fetched is False
    assert fetch_calls == 1

    # Assess two listings in completely different zones using the in-memory index
    l_sol, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "sol-1",
                "address": "Puerta del Sol 1",
                "latitude": 40.4170,
                "longitude": -3.7034,
                "zone": "Centro",
            }
        ),
    )
    l_bilbao, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "bilbao-1",
                "address": "Glorieta de Bilbao 1",
                "latitude": 40.4342,
                "longitude": -3.7038,
                "zone": "Chamberi",
            }
        ),
    )
    db_session.commit()

    t_sol = assess_listing_transit(
        db_session, l_sol, sample_settings, use_network=False, network_index=idx2
    )
    t_bilbao = assess_listing_transit(
        db_session, l_bilbao, sample_settings, use_network=False, network_index=idx2
    )
    db_session.commit()

    assert t_sol.nearest_metro_name == "Sol"
    assert t_sol.nearest_cercanias_name == "Sol"
    assert t_sol.bus_stops_within_300m == 1
    assert t_sol.source == "cache"
    assert t_sol.transit_score >= 85

    assert t_bilbao.nearest_metro_name == "Bilbao"
    assert t_bilbao.nearest_metro_distance_m is not None
    assert t_bilbao.nearest_metro_distance_m < 100.0
    assert t_bilbao.source == "cache"
    assert fetch_calls == 1

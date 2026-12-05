"""Tests for configuration loading and database persistence / price history."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.config import (
    SearchProfile,
    SearchesConfig,
    load_searches,
    save_searches,
)
from myrentmonitor.db import normalize_database_url, upsert_listing
from myrentmonitor.models import PriceHistory, RawListing

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_load_searches_from_repo_config() -> None:
    cfg_path = REPO_ROOT / "config" / "searches.yaml"
    cfg = load_searches(cfg_path)

    assert isinstance(cfg, SearchesConfig)
    assert len(cfg.searches) >= 3

    ids = {profile.id for profile in cfg.searches}
    assert {
        "madrid_centro_rooms",
        "madrid_capital_studios_1br",
        "madrid_surroundings_1br_2br",
    }.issubset(ids)

    rooms_profile = next(p for p in cfg.searches if p.id == "madrid_centro_rooms")
    assert rooms_profile.enabled is True
    assert "Centro" in rooms_profile.zones
    assert rooms_profile.property_types == ["room"]
    assert rooms_profile.exclude_seasonal is True
    assert rooms_profile.notify_on_price_drop_pct == 5.0
    assert set(rooms_profile.channels) == {"telegram", "email"}


def test_save_and_reload_searches_roundtrip(
    tmp_path: Path, sample_search_profile: SearchProfile
) -> None:
    target = tmp_path / "nested" / "searches.yaml"
    original = SearchesConfig(searches=[sample_search_profile])

    save_searches(original, target)
    reloaded = load_searches(target)

    assert reloaded == original


def test_load_searches_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_searches(tmp_path / "does_not_exist.yaml")


def test_normalize_database_url() -> None:
    assert (
        normalize_database_url("postgres://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("sqlite:///data/myrentmonitor.db")
        == "sqlite:///data/myrentmonitor.db"
    )


def test_upsert_listing_new_records_price_history(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    listing, is_new, price_drop_pct = upsert_listing(db_session, sample_raw_listing)
    db_session.commit()

    assert is_new is True
    assert price_drop_pct is None
    assert listing.id is not None
    assert listing.price == 950.0
    assert listing.price_per_sqm == 19.0
    assert listing.is_active is True

    history = db_session.scalars(
        select(PriceHistory).where(PriceHistory.listing_id == listing.id)
    ).all()
    assert len(history) == 1
    assert history[0].price == 950.0
    assert history[0].price_per_sqm == 19.0


def test_upsert_listing_deduplication_same_price_and_cross_source(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    first, is_new_1, drop_1 = upsert_listing(db_session, sample_raw_listing)
    db_session.commit()
    assert is_new_1 is True
    assert drop_1 is None

    # Same listing reported by another source with identical address/size/rooms/floor
    cross_source = sample_raw_listing.model_copy(
        update={
            "external_id": "fotocasa-999999",
            "source": "fotocasa_public",
            "url": "https://www.fotocasa.es/es/alquiler/vivienda/madrid/999999/d",
        }
    )
    second, is_new_2, drop_2 = upsert_listing(db_session, cross_source)
    db_session.commit()

    assert is_new_2 is False
    assert drop_2 is None
    assert second.id == first.id

    history = db_session.scalars(
        select(PriceHistory).where(PriceHistory.listing_id == first.id)
    ).all()
    assert len(history) == 1


def test_upsert_listing_price_drop_records_history_and_drop_pct(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    initial_raw = sample_raw_listing.model_copy(update={"price": 1000.0, "size_sqm": 50.0})
    listing, is_new, drop_pct = upsert_listing(db_session, initial_raw)
    db_session.commit()
    assert is_new is True
    assert drop_pct is None

    dropped_raw = initial_raw.model_copy(update={"price": 900.0})
    updated, is_new_2, drop_pct_2 = upsert_listing(db_session, dropped_raw)
    db_session.commit()

    assert is_new_2 is False
    assert updated.id == listing.id
    assert updated.price == 900.0
    assert updated.price_per_sqm == 18.0
    assert drop_pct_2 == 10.0

    history = db_session.scalars(
        select(PriceHistory)
        .where(PriceHistory.listing_id == listing.id)
        .order_by(PriceHistory.id)
    ).all()
    assert len(history) == 2
    assert [h.price for h in history] == [1000.0, 900.0]


def test_upsert_listing_price_increase_records_history_without_drop_pct(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    initial_raw = sample_raw_listing.model_copy(update={"price": 900.0})
    listing, _, _ = upsert_listing(db_session, initial_raw)
    db_session.commit()

    increased_raw = initial_raw.model_copy(update={"price": 960.0})
    updated, is_new, drop_pct = upsert_listing(db_session, increased_raw)
    db_session.commit()

    assert is_new is False
    assert updated.id == listing.id
    assert updated.price == 960.0
    assert drop_pct is None

    history = db_session.scalars(
        select(PriceHistory)
        .where(PriceHistory.listing_id == listing.id)
        .order_by(PriceHistory.id)
    ).all()
    assert len(history) == 2
    assert [h.price for h in history] == [900.0, 960.0]

"""Tests for cross-platform deduplication, price comparison, and stale handling."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.db import upsert_listing
from myrentmonitor.dedup import (
    compute_match_score,
    merge_duplicate_listings,
    normalize_street_address,
)
from myrentmonitor.models import (
    Listing,
    ListingSourceOffer,
    PriceHistory,
    RawListing,
    UserProfile,
    UserSavedListing,
    utcnow,
)
from myrentmonitor.pipeline import deactivate_stale_listings


def _make_listing(**overrides) -> RawListing:
    defaults = {
        "external_id": "ep-100",
        "source": "erasmusplay",
        "url": "https://erasmusplay.com/es/search/madrid.html?detail=100",
        "title": "Habitación privada en Calle Fuencarral 80",
        "description": "Habitación luminosa en piso compartido con ascensor y wifi.",
        "property_type": "room",
        "zone": "Centro",
        "municipality": "Madrid",
        "address": "Calle de Fuencarral, 80, 28004 Madrid",
        "latitude": 40.42680,
        "longitude": -3.70120,
        "price": 680.0,
        "size_sqm": 14.0,
        "rooms": 4,
        "is_shared": True,
        "max_roommates": 4,
        "has_private_bathroom": False,
        "available_from": date(2027, 1, 1),
    }
    defaults.update(overrides)
    return RawListing(**defaults)


def test_normalize_street_address() -> None:
    assert normalize_street_address("Calle de Fuencarral, 80, 28004 Madrid") == (
        "fuencarral",
        "80",
    )
    assert normalize_street_address("C/ Fuencarral 80, Centro") == ("fuencarral", "80")
    assert normalize_street_address("Avda. de América, 24") == ("america", "24")
    assert normalize_street_address("Vicálvaro URJC (Línea: 9) (28032)") == (
        "vicalvaro urjc",
        None,
    )


def test_compute_match_score_positives_and_rejections(db_session: Session) -> None:
    base_raw = _make_listing()
    canonical, _, _ = upsert_listing(db_session, base_raw)
    db_session.commit()

    # Same street + number + nearby geo + same size on Badi with slightly different price
    badi_dup = _make_listing(
        external_id="badi-200",
        source="badi",
        url="https://badi.com/es/rooms/200",
        title="Habitación luminosa en Fuencarral",
        address="C/ Fuencarral 80",
        latitude=40.42685,
        longitude=-3.70125,
        price=640.0,
        size_sqm=15.0,
    )
    score, reasons = compute_match_score(badi_dup, canonical)
    assert score >= 0.75
    assert "street_exact" in reasons

    # Distant coordinates (>400m) rejected even if address looks similar
    far_listing = badi_dup.model_copy(
        update={"latitude": 40.43500, "longitude": -3.69000}
    )
    score_far, _ = compute_match_score(far_listing, canonical)
    assert score_far == 0.0

    # Large price discrepancy (>35%) rejected
    overpriced = badi_dup.model_copy(update={"price": 1200.0})
    score_price, _ = compute_match_score(overpriced, canonical)
    assert score_price == 0.0

    # Conflicting street number on same street rejected
    other_num = badi_dup.model_copy(
        update={
            "address": "Calle Fuencarral 12",
            "title": "Habitación individual cerca de Gran Vía",
            "description": "Piso tranquilo recién pintado junto a Chueca.",
            "latitude": 40.42200,
            "longitude": -3.70080,
        }
    )
    score_num, _ = compute_match_score(other_num, canonical)
    assert score_num < 0.75


def test_upsert_listing_cross_platform_preserves_offers_and_picks_cheapest(
    db_session: Session,
) -> None:
    # 1. Erasmus Play arrives first at 680 €
    first_raw = _make_listing(source="erasmusplay", external_id="ep-1", price=680.0)
    listing, is_new, drop = upsert_listing(db_session, first_raw)
    db_session.commit()
    assert is_new is True
    assert drop is None
    assert listing.price == 680.0

    # 2. Aluni arrives with higher price (710 €) -> merges, keeps canonical at 680 €
    higher_raw = _make_listing(
        source="aluni",
        external_id="aluni-1",
        url="https://www.aluni.net/es/pisos-estudiantes/alquilar-habitacion/aluni-1",
        address="C/ Fuencarral 80, Centro",
        latitude=40.42682,
        longitude=-3.70118,
        price=710.0,
    )
    merged_1, is_new_2, drop_2 = upsert_listing(db_session, higher_raw)
    db_session.commit()
    assert is_new_2 is False
    assert drop_2 is None
    assert merged_1.id == listing.id
    assert merged_1.price == 680.0
    assert merged_1.source == "erasmusplay"

    # 3. Badi arrives cheaper (612 €) -> canonical switches to Badi & records price drop
    cheaper_raw = _make_listing(
        source="badi",
        external_id="badi-1",
        url="https://badi.com/es/rooms/badi-1",
        address="Calle Fuencarral 80",
        latitude=40.42681,
        longitude=-3.70121,
        price=612.0,
    )
    merged_2, is_new_3, drop_3 = upsert_listing(db_session, cheaper_raw)
    db_session.commit()
    assert is_new_3 is False
    assert merged_2.id == listing.id
    assert merged_2.price == 612.0
    assert merged_2.source == "badi"
    assert drop_3 == 10.0

    offers = db_session.scalars(
        select(ListingSourceOffer)
        .where(ListingSourceOffer.listing_id == listing.id)
        .order_by(ListingSourceOffer.price.asc())
    ).all()
    assert [(o.source, o.price) for o in offers] == [
        ("badi", 612.0),
        ("erasmusplay", 680.0),
        ("aluni", 710.0),
    ]

    history_prices = [
        h.price
        for h in db_session.scalars(
            select(PriceHistory)
            .where(PriceHistory.listing_id == listing.id)
            .order_by(PriceHistory.id.asc())
        ).all()
    ]
    assert history_prices == [680.0, 612.0]


def test_merge_duplicate_listings_retroactive_and_bookmarks(
    db_session: Session,
) -> None:
    user = UserProfile(id="u1", email="u1@example.com", display_name="User")
    db_session.add(user)
    db_session.flush()

    older = Listing(
        external_id="hom-1",
        source="homiii",
        fingerprint="fp_old",
        url="https://homiii.com/1",
        title="Habitación en Calle Velázquez 45",
        description="Exterior luminosa",
        property_type="room",
        zone="Salamanca",
        municipality="Madrid",
        address="Calle de Velázquez, 45",
        latitude=40.4270,
        longitude=-3.6838,
        price=750.0,
        size_sqm=14.0,
        is_shared=True,
        max_roommates=3,
        is_active=True,
    )
    newer = Listing(
        external_id="badi-1",
        source="badi",
        fingerprint="fp_new",
        url="https://badi.com/es/rooms/1",
        title="Room Calle Velazquez 45",
        description="Exterior",
        property_type="room",
        zone="Salamanca",
        municipality="Madrid",
        address="C/ Velazquez 45",
        latitude=40.42705,
        longitude=-3.68382,
        price=700.0,
        size_sqm=14.0,
        is_shared=True,
        max_roommates=3,
        is_active=True,
    )
    db_session.add_all([older, newer])
    db_session.flush()
    db_session.add(
        UserSavedListing(user_id=user.id, listing_id=newer.id, list_type="favorite")
    )
    db_session.commit()

    summary = merge_duplicate_listings(db_session)
    db_session.commit()

    assert summary["backfilled"] == 2
    assert summary["merged"] == 1
    assert summary["multi_platform_listings"] == 1

    remaining = db_session.scalars(select(Listing)).all()
    assert len(remaining) == 1
    canon = remaining[0]
    assert canon.price == 700.0
    assert canon.source == "badi"

    saved = db_session.scalars(select(UserSavedListing)).all()
    assert len(saved) == 1
    assert saved[0].listing_id == canon.id


def test_deactivate_stale_listings_switches_to_remaining_active_offer(
    db_session: Session,
) -> None:
    cheap_ep = _make_listing(source="erasmusplay", external_id="ep-9", price=600.0)
    listing, _, _ = upsert_listing(db_session, cheap_ep)
    alt_badi = _make_listing(
        source="badi",
        external_id="badi-9",
        url="https://badi.com/es/rooms/9",
        address="C/ Fuencarral 80",
        latitude=40.42682,
        longitude=-3.70122,
        price=650.0,
    )
    upsert_listing(db_session, alt_badi)
    db_session.commit()

    # Age only Erasmus Play offer beyond 48h
    ep_offer = db_session.scalar(
        select(ListingSourceOffer).where(ListingSourceOffer.source == "erasmusplay")
    )
    assert ep_offer is not None
    ep_offer.last_seen_at = utcnow() - timedelta(hours=72)
    db_session.commit()

    deactivated = deactivate_stale_listings(db_session, {"erasmusplay"})
    db_session.commit()

    assert deactivated == 0
    db_session.refresh(listing)
    assert listing.is_active is True
    assert listing.source == "badi"
    assert listing.price == 650.0

    # Now age Badi offer too -> listing becomes inactive
    badi_offer = db_session.scalar(
        select(ListingSourceOffer).where(ListingSourceOffer.source == "badi")
    )
    assert badi_offer is not None
    badi_offer.last_seen_at = utcnow() - timedelta(hours=72)
    db_session.commit()

    deactivated_2 = deactivate_stale_listings(db_session, {"badi"})
    db_session.commit()
    assert deactivated_2 == 1
    db_session.refresh(listing)
    assert listing.is_active is False

"""Tests for MyRentMonitor v2 multi-user auth, alerts, standard filters, images, and migrations."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from myrentmonitor.auth import SupabaseAuthClient
from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.connectors import MockMadridConnector, extract_rental_attributes
from myrentmonitor.db import (
    _ensure_columns,
    get_engine,
    get_or_create_user_profile,
    init_db,
    list_all_enabled_user_alerts,
    list_user_alerts,
    upsert_listing,
)
from myrentmonitor.models import (
    AIEvaluation,
    Listing,
    RawListing,
    SentAlert,
    TransitInfo,
    UserSearchAlert,
)
from myrentmonitor.notifications import dispatcher
from myrentmonitor.notifications.dispatcher import (
    dispatch_alerts,
    matches_search_profile,
)


# -----------------------------------------------------------------------------
# 1. UserProfile, UserSearchAlert & to_search_profile()
# -----------------------------------------------------------------------------


def test_user_profile_and_search_alert_to_search_profile(db_session: Session) -> None:
    profile = get_or_create_user_profile(
        db_session,
        user_id="user-uuid-001",
        email="  Ana.Garcia@Example.com ",
        display_name="Ana García",
    )
    assert profile.id == "user-uuid-001"
    assert profile.email == "ana.garcia@example.com"
    assert profile.display_name == "Ana García"

    # Calling again with same email/id returns existing record without duplicating
    same_profile = get_or_create_user_profile(
        db_session,
        user_id="user-uuid-001",
        email="ana.garcia@example.com",
    )
    assert same_profile.id == profile.id

    alert = UserSearchAlert(
        user_id=profile.id,
        name="Habitación suite Chamberí",
        enabled=True,
        zones_json=json.dumps(["Chamberi", "Centro"]),
        property_types_json=json.dumps(["room"]),
        min_price=450.0,
        max_price=750.0,
        min_sqm=12.0,
        min_opportunity_score=70,
        min_transit_score=65,
        exclude_seasonal=True,
        living_arrangement="shared",
        max_roommates=2,
        private_bathroom_only=True,
        terrace_only=False,
        elevator_only=True,
        furnished_only=True,
        utilities_included_only=True,
        notify_on_price_drop_pct=6.0,
        channels_json=json.dumps(["telegram", "email"]),
    )
    disabled_alert = UserSearchAlert(
        user_id=profile.id,
        name="Alerta pausada",
        enabled=False,
        living_arrangement="invalid_value",
    )
    db_session.add_all([alert, disabled_alert])
    db_session.commit()

    user_alerts = list_user_alerts(db_session, profile.id)
    assert len(user_alerts) == 2

    enabled_pairs = list_all_enabled_user_alerts(db_session)
    assert len(enabled_pairs) == 1
    assert enabled_pairs[0][0].id == alert.id
    assert enabled_pairs[0][1].id == profile.id

    sp = alert.to_search_profile()
    assert sp.id == f"user_alert_{alert.id}"
    assert sp.name == "Habitación suite Chamberí"
    assert sp.enabled is True
    assert sp.zones == ["Chamberi", "Centro"]
    assert sp.property_types == ["room"]
    assert sp.min_price == 450.0
    assert sp.max_price == 750.0
    assert sp.min_sqm == 12.0
    assert sp.min_opportunity_score == 70
    assert sp.min_transit_score == 65
    assert sp.exclude_seasonal is True
    assert sp.living_arrangement == "shared"
    assert sp.max_roommates == 2
    assert sp.private_bathroom_only is True
    assert sp.terrace_only is False
    assert sp.elevator_only is True
    assert sp.furnished_only is True
    assert sp.utilities_included_only is True
    assert sp.notify_on_price_drop_pct == 6.0
    assert sp.channels == ["telegram"]

    # Invalid living_arrangement falls back safely to "any"
    fallback_sp = disabled_alert.to_search_profile()
    assert fallback_sp.living_arrangement == "any"
    assert fallback_sp.enabled is False


# -----------------------------------------------------------------------------
# 2. SupabaseAuthClient.local_sign_in deterministic user IDs
# -----------------------------------------------------------------------------


def test_local_sign_in_deterministic_uuid5(sample_settings: Settings) -> None:
    assert SupabaseAuthClient.is_supabase_configured(sample_settings) is False

    configured = sample_settings.model_copy(
        update={
            "supabase_url": "https://demo-project.supabase.co",
            "supabase_anon_key": "anon-test-key",
        }
    )
    assert SupabaseAuthClient.is_supabase_configured(configured) is True

    u1 = SupabaseAuthClient.local_sign_in("User@Madrid.es", display_name="  Carlos ")
    u2 = SupabaseAuthClient.local_sign_in("  user@madrid.es  ")
    u3 = SupabaseAuthClient.local_sign_in("other@madrid.es")

    assert u1.id == u2.id
    assert u1.id != u3.id
    assert u1.email == "user@madrid.es"
    assert u1.display_name == "Carlos"
    assert u1.mode == "local"
    assert u1.access_token is None

    with pytest.raises(ValueError, match="Email"):
        SupabaseAuthClient.local_sign_in("   ")


# -----------------------------------------------------------------------------
# 3. matches_search_profile with all v2 standard filters
# -----------------------------------------------------------------------------


def _make_listing(
    *,
    property_type: str = "1br",
    is_shared: bool | None = False,
    max_roommates: int | None = None,
    has_private_bathroom: bool | None = True,
    has_terrace: bool | None = True,
    has_elevator: bool | None = True,
    is_furnished: bool | None = True,
) -> Listing:
    return Listing(
        id=1,
        external_id="ext-1",
        source="mock_madrid",
        fingerprint="fp-1",
        url="https://example.com/1",
        title="Vivienda de prueba",
        description="Descripción",
        property_type=property_type,
        zone="Chamberi",
        municipality="Madrid",
        price=900.0,
        size_sqm=45.0,
        has_elevator=has_elevator,
        is_furnished=is_furnished,
        is_shared=is_shared,
        max_roommates=max_roommates,
        has_private_bathroom=has_private_bathroom,
        has_terrace=has_terrace,
        is_active=True,
    )


def _make_eval(*, utilities_included: bool | None = True, score: int = 82) -> AIEvaluation:
    return AIEvaluation(
        listing_id=1,
        opportunity_score=score,
        is_seasonal=False,
        utilities_included=utilities_included,
        agency_fee_mentioned=False,
        summary="Buena oportunidad",
        model_used="heuristic",
    )


def _make_transit(score: int = 80) -> TransitInfo:
    return TransitInfo(
        listing_id=1,
        transit_score=score,
        nearest_metro_name="Bilbao",
        nearest_metro_distance_m=220.0,
        bus_stops_within_300m=3,
        source="overpass",
    )


def test_matches_search_profile_v2_standard_filters() -> None:
    base_profile = SearchProfile(
        id="p1",
        name="Filtro base",
        zones=["Chamberi"],
        property_types=["room", "studio", "1br"],
        min_opportunity_score=70,
        min_transit_score=60,
    )
    ev_util = _make_eval(utilities_included=True)
    ev_no_util = _make_eval(utilities_included=False)
    tr = _make_transit(80)

    entire_flat = _make_listing(
        property_type="1br",
        is_shared=False,
        max_roommates=None,
        has_private_bathroom=True,
        has_terrace=True,
        has_elevator=True,
        is_furnished=True,
    )
    shared_room = _make_listing(
        property_type="room",
        is_shared=True,
        max_roommates=3,
        has_private_bathroom=False,
        has_terrace=False,
        has_elevator=False,
        is_furnished=False,
    )
    # Even if is_shared is None, property_type == "room" counts as shared
    implicit_shared_room = _make_listing(property_type="room", is_shared=None)

    # living_arrangement: entire_place vs shared vs any
    entire_only = base_profile.model_copy(update={"living_arrangement": "entire_place"})
    shared_only = base_profile.model_copy(update={"living_arrangement": "shared"})

    assert matches_search_profile(entire_flat, ev_util, tr, entire_only) is True
    assert matches_search_profile(shared_room, ev_util, tr, entire_only) is False
    assert matches_search_profile(implicit_shared_room, ev_util, tr, entire_only) is False

    assert matches_search_profile(shared_room, ev_util, tr, shared_only) is True
    assert matches_search_profile(implicit_shared_room, ev_util, tr, shared_only) is True
    assert matches_search_profile(entire_flat, ev_util, tr, shared_only) is False

    # max_roommates
    max2 = shared_only.model_copy(update={"max_roommates": 2})
    max3 = shared_only.model_copy(update={"max_roommates": 3})
    assert matches_search_profile(shared_room, ev_util, tr, max2) is False
    assert matches_search_profile(shared_room, ev_util, tr, max3) is True
    assert matches_search_profile(implicit_shared_room, ev_util, tr, max2) is True

    # private_bathroom_only
    priv_bath = base_profile.model_copy(update={"private_bathroom_only": True})
    assert matches_search_profile(entire_flat, ev_util, tr, priv_bath) is True
    assert matches_search_profile(shared_room, ev_util, tr, priv_bath) is False

    # terrace_only
    terrace = base_profile.model_copy(update={"terrace_only": True})
    assert matches_search_profile(entire_flat, ev_util, tr, terrace) is True
    assert matches_search_profile(shared_room, ev_util, tr, terrace) is False

    # elevator_only
    elevator = base_profile.model_copy(update={"elevator_only": True})
    assert matches_search_profile(entire_flat, ev_util, tr, elevator) is True
    assert matches_search_profile(shared_room, ev_util, tr, elevator) is False

    # furnished_only
    furnished = base_profile.model_copy(update={"furnished_only": True})
    assert matches_search_profile(entire_flat, ev_util, tr, furnished) is True
    assert matches_search_profile(shared_room, ev_util, tr, furnished) is False

    # utilities_included_only
    utilities = base_profile.model_copy(
        update={"utilities_included_only": True, "min_opportunity_score": 0}
    )
    assert matches_search_profile(entire_flat, ev_util, tr, utilities) is True
    assert matches_search_profile(entire_flat, ev_no_util, tr, utilities) is False
    assert matches_search_profile(entire_flat, None, tr, utilities) is False


# -----------------------------------------------------------------------------
# 4. Per-user dispatch_alerts routing & independent SentAlert.user_id dedup
# -----------------------------------------------------------------------------


def test_dispatch_alerts_per_user_routing_and_independent_dedup(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing, _, _ = upsert_listing(db_session, sample_raw_listing)
    evaluation = AIEvaluation(
        listing_id=listing.id,
        opportunity_score=86,
        is_seasonal=False,
        utilities_included=True,
        agency_fee_mentioned=False,
        summary="Muy buen precio en Arganzuela",
        model_used="heuristic",
    )
    transit = TransitInfo(
        listing_id=listing.id,
        transit_score=84,
        nearest_metro_name="Delicias",
        nearest_metro_distance_m=240.0,
        bus_stops_within_300m=4,
        source="overpass",
    )
    db_session.add_all([evaluation, transit])

    user_a = get_or_create_user_profile(
        db_session,
        user_id="user-a",
        email="alice@example.com",
        display_name="Alice",
    )
    user_a.telegram_chat_id = "111111"

    user_b = get_or_create_user_profile(
        db_session,
        user_id="user-b",
        email="bob@example.com",
        display_name="Bob",
    )
    user_b.telegram_chat_id = "222222"

    db_session.commit()

    profile = SearchProfile(
        id="shared_search_id",
        name="Arganzuela 1BR",
        zones=["Arganzuela"],
        property_types=["1br"],
        min_opportunity_score=70,
        min_transit_score=60,
        channels=["telegram"],
    )

    configured_settings = sample_settings.model_copy(
        update={
            "telegram_bot_token": "bot-token-test",
            "telegram_chat_id": "999999",
        }
    )

    telegram_calls: list[tuple[str, str]] = []

    def fake_send_telegram(token: str, chat_id: str, html_text: str) -> bool:
        telegram_calls.append((token, chat_id))
        return True

    monkeypatch.setattr(dispatcher, "send_telegram_message", fake_send_telegram)

    # 1. Dispatch for User A
    sent_a = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [profile],
        configured_settings,
        user_profile=user_a,
    )
    assert len(sent_a) == 1
    assert {s.user_id for s in sent_a} == {"user-a"}
    assert telegram_calls == [("bot-token-test", "111111")]

    # 2. Dispatch for User B on the SAME listing and SAME search_id: must NOT be blocked by User A
    sent_b = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [profile],
        configured_settings,
        user_profile=user_b,
    )
    assert len(sent_b) == 1
    assert {s.user_id for s in sent_b} == {"user-b"}
    assert telegram_calls[-1] == ("bot-token-test", "222222")

    # 3. Re-dispatch for User A: must be deduplicated (0 new alerts)
    sent_a_again = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [profile],
        configured_settings,
        user_profile=user_a,
    )
    assert sent_a_again == []

    # 4. Global fallback dispatch (user_profile=None): independent from per-user alerts
    sent_global = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [profile],
        configured_settings,
        user_profile=None,
    )
    assert len(sent_global) == 1
    assert {s.user_id for s in sent_global} == {None}
    assert telegram_calls[-1] == ("bot-token-test", "999999")

    total_rows = db_session.scalars(select(SentAlert)).all()
    assert len(total_rows) == 3


# -----------------------------------------------------------------------------
# 5. extract_rental_attributes & MockMadridConnector v2 attributes + images
# -----------------------------------------------------------------------------


def test_extract_rental_attributes_spanish_patterns() -> None:
    room_suite = extract_rental_attributes(
        "Habitación luminosa con baño en suite y terraza en Chamberí",
        "Piso tranquilo de 3 habitaciones junto a Metro Bilbao.",
        "room",
    )
    assert room_suite["is_shared"] is True
    assert room_suite["max_roommates"] == 3
    assert room_suite["has_private_bathroom"] is True
    assert room_suite["has_terrace"] is True

    room_shared_bath = extract_rental_attributes(
        "Habitación exterior en piso compartido",
        "Compartido con 2 personas. Baño compartido y sin terraza.",
        "room",
    )
    assert room_shared_bath["is_shared"] is True
    assert room_shared_bath["max_roommates"] == 2
    assert room_shared_bath["has_private_bathroom"] is False
    assert room_shared_bath["has_terrace"] is False

    entire_flat = extract_rental_attributes(
        "Piso de 2 habitaciones con balcón en Retiro",
        "Vivienda completa recién reformada con 2 dormitorios y ascensor.",
        "2br",
    )
    assert entire_flat["is_shared"] is False
    assert entire_flat["max_roommates"] is None
    assert entire_flat["has_terrace"] is True


def test_mock_madrid_connector_populates_images_and_v2_attributes(
    db_session: Session,
    sample_search_profile: SearchProfile,
    sample_settings: Settings,
) -> None:
    connector = MockMadridConnector()
    listings = connector.fetch([sample_search_profile], sample_settings)
    assert len(listings) == 18

    shared_count = 0
    private_bath_count = 0
    terrace_count = 0

    for raw in listings:
        assert len(raw.image_urls) >= 3
        for url in raw.image_urls:
            parsed = urlparse(url)
            assert parsed.scheme in ("http", "https")
            assert parsed.netloc

        assert raw.is_shared is not None
        if raw.is_shared:
            shared_count += 1
            assert raw.max_roommates is not None and raw.max_roommates >= 1
        if raw.has_private_bathroom is True:
            private_bath_count += 1
        if raw.has_terrace is True:
            terrace_count += 1

    assert shared_count >= 4
    assert private_bath_count >= 1
    assert terrace_count >= 3

    # Verify upsert_listing persists image_urls_json and v2 columns
    persisted, is_new, _ = upsert_listing(db_session, listings[0])
    db_session.commit()
    assert is_new is True
    assert json.loads(persisted.image_urls_json) == listings[0].image_urls
    assert persisted.is_shared == listings[0].is_shared
    assert persisted.max_roommates == listings[0].max_roommates
    assert persisted.has_private_bathroom == listings[0].has_private_bathroom
    assert persisted.has_terrace == listings[0].has_terrace


# -----------------------------------------------------------------------------
# 6. Idempotent _ensure_columns migration on legacy SQLite database
# -----------------------------------------------------------------------------


def test_ensure_columns_idempotent_migration_on_legacy_sqlite(tmp_path: Path) -> None:
    legacy_db = tmp_path / "legacy_v1.db"
    legacy_url = f"sqlite:///{legacy_db.as_posix()}"

    engine = get_engine(legacy_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE listings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        external_id VARCHAR(128) NOT NULL,
                        source VARCHAR(64) NOT NULL,
                        fingerprint VARCHAR(64) NOT NULL,
                        url TEXT NOT NULL,
                        title VARCHAR(512) NOT NULL,
                        description TEXT NOT NULL DEFAULT '',
                        property_type VARCHAR(32) NOT NULL,
                        zone VARCHAR(128) NOT NULL,
                        municipality VARCHAR(128) NOT NULL DEFAULT 'Madrid',
                        price FLOAT NOT NULL,
                        is_active BOOLEAN NOT NULL DEFAULT 1,
                        first_seen_at DATETIME NOT NULL,
                        last_seen_at DATETIME NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE sent_alerts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        listing_id INTEGER NOT NULL,
                        search_id VARCHAR(128) NOT NULL,
                        channel VARCHAR(32) NOT NULL,
                        alert_type VARCHAR(32) NOT NULL,
                        sent_at DATETIME NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO listings (
                        external_id, source, fingerprint, url, title,
                        property_type, zone, price, first_seen_at, last_seen_at
                    ) VALUES (
                        'old-1', 'mock_madrid', 'legacy-fp-1', 'https://example.com/old-1',
                        'Piso antiguo v1', '1br', 'Centro', 950.0,
                        '2026-01-01 00:00:00', '2026-01-01 00:00:00'
                    )
                    """
                )
            )

        # First migration via init_db (creates missing tables + adds missing v2 columns)
        migrated_engine = init_db(legacy_url)
        try:
            inspector = inspect(migrated_engine)
            listing_cols = {c["name"] for c in inspector.get_columns("listings")}
            assert {
                "image_urls_json",
                "is_shared",
                "max_roommates",
                "has_private_bathroom",
                "has_terrace",
            }.issubset(listing_cols)

            sent_alert_cols = {c["name"] for c in inspector.get_columns("sent_alerts")}
            assert "user_id" in sent_alert_cols

            sent_alert_indexes = {
                idx["name"] for idx in inspector.get_indexes("sent_alerts")
            }
            assert "ix_sent_alerts_user_id" in sent_alert_indexes

            # Existing row survives with default image_urls_json == '[]'
            with migrated_engine.connect() as conn:
                row = conn.execute(
                    text("SELECT image_urls_json, is_shared FROM listings WHERE external_id = 'old-1'")
                ).one()
                assert row[0] == "[]"
                assert row[1] is None

            # Second call is completely idempotent
            _ensure_columns(migrated_engine)
            second_engine = init_db(legacy_url)
            second_engine.dispose()
        finally:
            migrated_engine.dispose()
    finally:
        engine.dispose()


# -----------------------------------------------------------------------------
# 7. Per-user saved listings (Favorites & Watch Later)
# -----------------------------------------------------------------------------


def test_saved_listings_toggle_notes_and_user_isolation(
    db_session: Session,
    sample_raw_listing: RawListing,
) -> None:
    from myrentmonitor.db import (
        get_user_saved_map,
        list_user_saved_listings,
        toggle_saved_listing,
        update_saved_listing_note,
    )

    listing, _, _ = upsert_listing(db_session, sample_raw_listing)
    user_a = get_or_create_user_profile(
        db_session, user_id="saved-user-a", email="a@madrid.test", display_name="User A"
    )
    user_b = get_or_create_user_profile(
        db_session, user_id="saved-user-b", email="b@madrid.test", display_name="User B"
    )

    # User A saves as favorite and watch_later
    assert toggle_saved_listing(db_session, user_a.id, listing.id, "favorite") is True
    assert toggle_saved_listing(db_session, user_a.id, listing.id, "watch_later") is True

    # Add personal note on favorite
    assert (
        update_saved_listing_note(
            db_session, user_a.id, listing.id, "favorite", "Llamar el lunes"
        )
        is True
    )

    saved_a = get_user_saved_map(db_session, user_a.id)
    assert listing.id in saved_a
    assert saved_a[listing.id]["favorite"] == "Llamar el lunes"
    assert saved_a[listing.id]["watch_later"] is None

    # User B has zero saved items (strict per-user isolation)
    assert get_user_saved_map(db_session, user_b.id) == {}
    assert list_user_saved_listings(db_session, user_b.id) == []

    # Filtering by list_type works
    assert len(list_user_saved_listings(db_session, user_a.id, "favorite")) == 1
    assert len(list_user_saved_listings(db_session, user_a.id, "watch_later")) == 1

    # Toggling again removes favorite while keeping watch_later
    assert toggle_saved_listing(db_session, user_a.id, listing.id, "favorite") is False
    saved_a_after = get_user_saved_map(db_session, user_a.id)
    assert "favorite" not in saved_a_after[listing.id]
    assert "watch_later" in saved_a_after[listing.id]

    # Invalid list_type raises ValueError
    with pytest.raises(ValueError, match="Invalid list_type"):
        toggle_saved_listing(db_session, user_a.id, listing.id, "archived")


# -----------------------------------------------------------------------------
# 8. UserProfile account fields, update_user_profile & immutable email
# -----------------------------------------------------------------------------


def test_user_profile_signup_fields_and_update_keeps_email_immutable(
    db_session: Session,
) -> None:
    from myrentmonitor.db import update_user_profile

    profile = get_or_create_user_profile(
        db_session,
        user_id="acct-user-1",
        email="Laura@Madrid.Test",
        display_name="Laura",
        phone_number="+34 600 111 222",
        telegram_username="@laura_mad",
        telegram_chat_id="987654",
        monthly_budget=950.0,
    )
    assert profile.email == "laura@madrid.test"
    assert profile.display_name == "Laura"
    assert profile.phone_number == "+34 600 111 222"
    assert profile.telegram_username == "laura_mad"
    assert profile.telegram_chat_id == "987654"
    assert profile.monthly_budget == 950.0

    updated = update_user_profile(
        db_session,
        profile.id,
        display_name="Laura García",
        phone_number="+34 611 999 888",
        telegram_username="@laura_g",
        telegram_chat_id="123456",
        monthly_budget=1100.0,
    )
    assert updated is not None
    assert updated.email == "laura@madrid.test"  # Email remains immutable
    assert updated.display_name == "Laura García"
    assert updated.phone_number == "+34 611 999 888"
    assert updated.telegram_username == "laura_g"
    assert updated.telegram_chat_id == "123456"
    assert updated.monthly_budget == 1100.0


def test_local_auth_bypass_only_allowed_on_localhost_never_deployed() -> None:
    from myrentmonitor.auth import is_local_auth_bypass_allowed

    supabase_cfg = Settings(
        _env_file=None,
        supabase_url="https://demo.supabase.co",
        supabase_anon_key="anon-key",
        allow_local_auth_bypass=False,
    )
    supabase_bypass_cfg = Settings(
        _env_file=None,
        supabase_url="https://demo.supabase.co",
        supabase_anon_key="anon-key",
        allow_local_auth_bypass=True,
    )
    local_only_cfg = Settings(_env_file=None, allow_local_auth_bypass=False)

    # With Supabase configured and bypass off -> blocked even on localhost
    assert (
        is_local_auth_bypass_allowed(
            supabase_cfg, request_host="localhost:8501", environ={}
        )
        is False
    )

    # With bypass enabled on localhost / 127.0.0.1 / [::1] -> allowed
    for local_host in ("localhost:8501", "127.0.0.1:8501", "[::1]:8501", "localhost"):
        assert (
            is_local_auth_bypass_allowed(
                supabase_bypass_cfg, request_host=local_host, environ={}
            )
            is True
        )

    # Without Supabase configured on localhost -> allowed
    assert (
        is_local_auth_bypass_allowed(
            local_only_cfg, request_host="localhost:8501", environ={}
        )
        is True
    )

    # On any non-localhost domain -> NEVER allowed, even with bypass=True
    for public_host in ("myrentmonitor.streamlit.app", "app.example.com:443", "192.168.1.20:8501"):
        assert (
            is_local_auth_bypass_allowed(
                supabase_bypass_cfg, request_host=public_host, environ={}
            )
            is False
        )
        assert (
            is_local_auth_bypass_allowed(
                local_only_cfg, request_host=public_host, environ={}
            )
            is False
        )

    # On any deployed/cloud env var -> NEVER allowed, even on localhost with bypass=True
    for env_key in ("STREAMLIT_SHARING_MODE", "RENDER", "FLY_APP_NAME", "RAILWAY_ENVIRONMENT", "VERCEL"):
        assert (
            is_local_auth_bypass_allowed(
                supabase_bypass_cfg,
                request_host="localhost:8501",
                environ={env_key: "1"},
            )
            is False
        )

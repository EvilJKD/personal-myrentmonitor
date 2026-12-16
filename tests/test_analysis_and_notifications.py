"""Offline tests for market trends, heuristic evaluation, formatting, and alert dispatching."""

from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.analysis.gemini_evaluator import (
    HEURISTIC_MODEL_NAME,
    evaluate_and_save,
    evaluate_batch_and_save,
    evaluate_listing_heuristic,
    refresh_price_vs_zone_without_ai,
)
from myrentmonitor.models import AIEvaluation, OpportunityEvaluation, RawListing, SentAlert, TransitInfo
from myrentmonitor.analysis.trends import (
    compute_daily_zone_stats,
    compute_price_vs_zone_pct,
    get_zone_benchmark,
)
from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.db import upsert_listing
from myrentmonitor.notifications.dispatcher import (
    dispatch_alerts,
    matches_search_profile,
)
from myrentmonitor.notifications.email_notifier import format_email_html
from myrentmonitor.notifications.telegram import format_telegram_message


def test_compute_daily_zone_stats_and_benchmark(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    prices = [900.0, 1000.0, 1100.0]
    for idx, price in enumerate(prices, start=1):
        raw = sample_raw_listing.model_copy(
            update={
                "external_id": f"stat-{idx}",
                "address": f"Paseo de las Delicias {10 + idx}",
                "price": price,
                "size_sqm": 50.0,
            }
        )
        upsert_listing(db_session, raw)

    # Inactive listing should be excluded from daily stats
    inactive_raw = sample_raw_listing.model_copy(
        update={
            "external_id": "stat-inactive",
            "address": "Paseo de las Delicias 99",
            "price": 5000.0,
            "size_sqm": 50.0,
        }
    )
    inactive_listing, _, _ = upsert_listing(db_session, inactive_raw)
    inactive_listing.is_active = False
    db_session.commit()

    stat_day = date(2026, 5, 1)
    stats = compute_daily_zone_stats(db_session, target_date=stat_day)
    db_session.commit()

    assert len(stats) == 1
    stat = stats[0]
    assert stat.zone == "Arganzuela"
    assert stat.property_type == "1br"
    assert stat.listing_count == 3
    assert stat.avg_price == 1000.0
    assert stat.median_price == 1000.0
    assert stat.avg_price_per_sqm == 20.0
    assert stat.median_price_per_sqm == 20.0

    # Idempotent upsert on same date
    stats_again = compute_daily_zone_stats(db_session, target_date=stat_day)
    db_session.commit()
    assert len(stats_again) == 1
    assert stats_again[0].id == stat.id

    # Case-insensitive lookup
    benchmark = get_zone_benchmark(db_session, "arganzuela", "1BR")
    assert benchmark is not None
    assert benchmark["avg_price"] == 1000.0
    assert benchmark["listing_count"] == 3


def test_compute_price_vs_zone_pct(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    cheap_listing, _, _ = upsert_listing(
        db_session, sample_raw_listing.model_copy(update={"price": 900.0})
    )
    expensive_listing, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "expensive-1",
                "address": "Calle Otra 5",
                "price": 1150.0,
            }
        ),
    )
    db_session.commit()

    benchmark = {"avg_price": 1000.0, "avg_price_per_sqm": 20.0}
    assert compute_price_vs_zone_pct(cheap_listing, benchmark) == -10.0
    assert compute_price_vs_zone_pct(expensive_listing, benchmark) == 15.0
    assert compute_price_vs_zone_pct(cheap_listing, None) is None


def test_heuristic_evaluation_bargain_and_seasonal_trap(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
) -> None:
    bargain, _, _ = upsert_listing(
        db_session, sample_raw_listing.model_copy(update={"price": 850.0})
    )
    transit = TransitInfo(
        listing_id=bargain.id,
        transit_score=90,
        nearest_metro_name="Delicias",
        nearest_metro_distance_m=180.0,
        nearest_metro_lines="L3",
        bus_stops_within_300m=4,
        nearest_bus_distance_m=90.0,
        summary="Metro Delicias (L3) at 180m",
        source="overpass",
    )
    db_session.add(transit)
    db_session.commit()

    benchmark = {"zone": "Arganzuela", "avg_price": 1000.0, "median_price": 1000.0}
    saved_eval = evaluate_and_save(
        db_session, bargain, benchmark, transit, sample_settings
    )
    db_session.commit()

    assert saved_eval.model_used == HEURISTIC_MODEL_NAME
    assert saved_eval.opportunity_score >= 80
    assert saved_eval.is_seasonal is False
    assert saved_eval.utilities_included is True
    assert saved_eval.agency_fee_mentioned is False
    assert saved_eval.price_vs_zone_pct == -15.0
    assert len(json.loads(saved_eval.pros)) >= 2

    # Seasonal + agency fee trap
    trap_raw = sample_raw_listing.model_copy(
        update={
            "external_id": "trap-01",
            "address": "Calle de Argumosa 99",
            "title": "Estudio en Centro - Alquiler de temporada",
            "description": (
                "Estancia temporal máximo 11 meses. Honorarios de agencia 1 mes + IVA. "
                "Suministros aparte. Interior sin ascensor."
            ),
            "price": 1250.0,
            "has_elevator": False,
        }
    )
    trap_listing, _, _ = upsert_listing(db_session, trap_raw)
    db_session.commit()

    trap_eval = evaluate_listing_heuristic(trap_listing, benchmark, transit=None)
    assert trap_eval.is_seasonal is True
    assert trap_eval.utilities_included is False
    assert trap_eval.agency_fee_mentioned is True
    assert trap_eval.opportunity_score < saved_eval.opportunity_score
    assert len(trap_eval.cons) >= 2


def test_matches_search_profile_filters_seasonal_and_transit(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_search_profile: SearchProfile,
) -> None:
    listing, _, _ = upsert_listing(db_session, sample_raw_listing)
    evaluation = AIEvaluation(
        listing_id=listing.id,
        opportunity_score=82,
        is_seasonal=False,
        utilities_included=True,
        agency_fee_mentioned=False,
        price_vs_zone_pct=-10.0,
        pros=json.dumps(["Precio competitivo"]),
        cons=json.dumps([]),
        summary="Buena oportunidad en Arganzuela.",
        model_used=HEURISTIC_MODEL_NAME,
    )
    transit = TransitInfo(
        listing_id=listing.id,
        transit_score=75,
        nearest_metro_name="Delicias",
        nearest_metro_distance_m=220.0,
        bus_stops_within_300m=3,
        nearest_bus_distance_m=110.0,
        summary="Metro Delicias at 220m",
        source="overpass",
    )
    db_session.add_all([evaluation, transit])
    db_session.commit()

    # Exact match
    assert matches_search_profile(listing, evaluation, transit, sample_search_profile) is True

    # Disabled profile
    disabled = sample_search_profile.model_copy(update={"enabled": False})
    assert matches_search_profile(listing, evaluation, transit, disabled) is False

    # Zone mismatch
    other_zone = sample_search_profile.model_copy(update={"zones": ["Getafe"]})
    assert matches_search_profile(listing, evaluation, transit, other_zone) is False

    # Price exceeds max_price
    tight_budget = sample_search_profile.model_copy(update={"max_price": 800.0})
    assert matches_search_profile(listing, evaluation, transit, tight_budget) is False

    # Min transit score filter
    strict_transit = sample_search_profile.model_copy(update={"min_transit_score": 85})
    assert matches_search_profile(listing, evaluation, transit, strict_transit) is False
    assert matches_search_profile(listing, evaluation, None, sample_search_profile) is False

    # Seasonal exclusion
    evaluation.is_seasonal = True
    assert matches_search_profile(listing, evaluation, transit, sample_search_profile) is False

    allow_seasonal = sample_search_profile.model_copy(update={"exclude_seasonal": False})
    assert matches_search_profile(listing, evaluation, transit, allow_seasonal) is True


def test_telegram_and_email_formatting(
    db_session: Session, sample_raw_listing: RawListing
) -> None:
    raw = sample_raw_listing.model_copy(
        update={"title": "Piso <Nuevo> & Luminoso en Arganzuela"}
    )
    listing, _, _ = upsert_listing(db_session, raw)
    evaluation = AIEvaluation(
        listing_id=listing.id,
        opportunity_score=86,
        is_seasonal=False,
        utilities_included=True,
        agency_fee_mentioned=False,
        price_vs_zone_pct=-12.5,
        pros=json.dumps(["Precio competitivo", "Recién reformado"]),
        cons=json.dumps(["Tercera planta"]),
        summary="Excelente oportunidad en Arganzuela.",
        model_used=HEURISTIC_MODEL_NAME,
    )
    transit = TransitInfo(
        listing_id=listing.id,
        transit_score=88,
        nearest_metro_name="Delicias",
        nearest_metro_distance_m=180.0,
        nearest_metro_lines="L3",
        nearest_cercanias_name="Delicias",
        nearest_cercanias_distance_m=320.0,
        bus_stops_within_300m=4,
        nearest_bus_distance_m=95.0,
        summary="Metro Delicias (L3) at 180m",
        source="overpass",
    )
    db_session.add_all([evaluation, transit])
    db_session.commit()

    # Telegram HTML escaping + content
    tg_new = format_telegram_message(listing, evaluation, transit, "new_listing")
    assert "Nueva oportunidad detectada" in tg_new
    assert "&lt;Nuevo&gt; &amp; Luminoso" in tg_new
    assert "88/100" in tg_new
    assert "86/100" in tg_new
    assert "Delicias" in tg_new
    assert listing.url in tg_new

    tg_drop = format_telegram_message(
        listing, evaluation, transit, "price_drop", price_drop_pct=8.5
    )
    assert "Bajada de precio (-8.5%)" in tg_drop

    # Email subject + HTML body
    subj_new, html_new = format_email_html(listing, evaluation, transit, "new_listing")
    assert "[MyRentMonitor]" in subj_new
    assert "(86/100)" in subj_new
    assert "&lt;Nuevo&gt; &amp; Luminoso" in html_new
    assert "Transporte público (88/100)" in html_new
    assert "Ver anuncio original" in html_new

    subj_drop, html_drop = format_email_html(
        listing, evaluation, transit, "price_drop", price_drop_pct=8.5
    )
    assert "Bajada -8.5%" in subj_drop
    assert "-8.5%" in html_drop


def test_dispatch_alerts_deduplication_and_price_drop_threshold(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_search_profile: SearchProfile,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing, _, _ = upsert_listing(db_session, sample_raw_listing)
    evaluation = AIEvaluation(
        listing_id=listing.id,
        opportunity_score=85,
        is_seasonal=False,
        utilities_included=True,
        agency_fee_mentioned=False,
        price_vs_zone_pct=-10.0,
        pros=json.dumps(["Buen precio"]),
        cons=json.dumps([]),
        summary="Muy buena opción.",
        model_used=HEURISTIC_MODEL_NAME,
    )
    transit = TransitInfo(
        listing_id=listing.id,
        transit_score=80,
        nearest_metro_name="Delicias",
        nearest_metro_distance_m=200.0,
        bus_stops_within_300m=3,
        nearest_bus_distance_m=100.0,
        summary="Metro Delicias at 200m",
        source="overpass",
    )
    db_session.add_all([evaluation, transit])
    db_session.commit()

    configured_settings = sample_settings.model_copy(
        update={
            "telegram_bot_token": "test-bot-token",
            "telegram_chat_id": "123456",
            "smtp_host": "smtp.example.com",
            "smtp_user": "bot@example.com",
            "smtp_password": "secret",
            "email_to": "user@example.com",
        }
    )

    telegram_calls: list[str] = []
    email_calls: list[str] = []

    def fake_send_telegram(bot_token: str, chat_id: str, html_text: str) -> bool:
        telegram_calls.append(html_text)
        return True

    def fake_send_email(settings: Settings, subject: str, html_body: str) -> bool:
        email_calls.append(subject)
        return True

    monkeypatch.setattr(
        "myrentmonitor.notifications.dispatcher.send_telegram_message",
        fake_send_telegram,
    )
    monkeypatch.setattr(
        "myrentmonitor.notifications.dispatcher.send_email",
        fake_send_email,
    )

    # Dry-run should not send or persist SentAlert rows
    dry_alerts = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        dry_run=True,
    )
    assert len(dry_alerts) == 2
    assert len(telegram_calls) == 0
    assert len(email_calls) == 0
    assert db_session.scalars(select(SentAlert)).all() == []

    # First live dispatch: sends telegram + email and persists 2 SentAlert rows
    sent_1 = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        dry_run=False,
    )
    db_session.commit()
    assert len(sent_1) == 2
    assert len(telegram_calls) == 1
    assert len(email_calls) == 1

    # Second identical dispatch: deduplicated via SentAlert
    sent_2 = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        dry_run=False,
    )
    db_session.commit()
    assert sent_2 == []
    assert len(telegram_calls) == 1
    assert len(email_calls) == 1

    # Small price drop below threshold (3.0% < 5.0%): skipped
    sent_small_drop = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        price_drop_pct=3.0,
        dry_run=False,
    )
    assert sent_small_drop == []

    # Significant price drop (8.0% >= 5.0%): dispatches new alert_type="price_drop"
    sent_drop = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        price_drop_pct=8.0,
        dry_run=False,
    )
    db_session.commit()
    assert len(sent_drop) == 2
    assert all(a.alert_type == "price_drop" for a in sent_drop)
    assert len(telegram_calls) == 2
    assert len(email_calls) == 2

    # Repeated price_drop dispatch: deduplicated
    sent_drop_dup = dispatch_alerts(
        db_session,
        listing,
        evaluation,
        transit,
        [sample_search_profile],
        configured_settings,
        price_drop_pct=8.0,
        dry_run=False,
    )
    assert sent_drop_dup == []

    all_alerts = db_session.scalars(select(SentAlert)).all()
    assert len(all_alerts) == 4


def test_evaluate_batch_and_save_prefilters_batches_and_enforces_cap(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2 qualifying listings + 1 low-score seasonal/agency trap + 1 short-text listing
    l1, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "batch-good-1",
                "address": "Calle Ferrocarril 10",
                "title": "Piso luminoso reformado junto a Metro Delicias",
                "description": "Piso exterior con ascensor, amueblado, sin comision de agencia y gastos incluidos.",
                "price": 850.0,
            }
        ),
    )
    l2, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "batch-good-2",
                "address": "Calle Embajadores 40",
                "title": "Apartamento amplio con terraza en Arganzuela",
                "description": "Exterior con terraza, aire acondicionado, recien reformado, trato directo propietario.",
                "price": 900.0,
            }
        ),
    )
    l3_bad, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "batch-bad-seasonal",
                "address": "Calle Batalla del Salado 5",
                "title": "Sotano interior de temporada",
                "description": "Alquiler de temporada 4 meses, sotano sin ascensor, honorarios de agencia y gastos aparte.",
                "has_elevator": False,
                "is_furnished": False,
                "price": 1350.0,
                "size_sqm": 25.0,
            }
        ),
    )
    l4_short, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "batch-short",
                "address": "Calle Tomas Breton 12",
                "title": "Piso Madrid",
                "description": "Alquiler.",
                "price": 950.0,
            }
        ),
    )
    db_session.commit()

    batch_calls: list[list[int]] = []

    def fake_batch_call(items, settings):
        batch_calls.append([item[0].id for item in items])
        return {
            item[0].id: OpportunityEvaluation(
                opportunity_score=91,
                is_seasonal=False,
                utilities_included=True,
                agency_fee_mentioned=False,
                price_vs_zone_pct=-12.0,
                pros=["Buen precio", "Sin comision"],
                cons=["Ninguno relevante"],
                summary="Evaluado en lote por Gemini.",
                model_used=settings.gemini_model,
            )
            for item in items
        }

    monkeypatch.setattr(
        "myrentmonitor.analysis.gemini_evaluator.evaluate_listings_gemini_batch",
        fake_batch_call,
    )

    cfg = sample_settings.model_copy(
        update={
            "gemini_api_key": "test-key",
            "gemini_model": "gemini-2.5-flash",
            "gemini_batch_size": 10,
            "gemini_max_requests_per_run": 1,
            "gemini_prefilter_min_score": 55,
        }
    )

    benchmark = {"zone": "Arganzuela", "avg_price": 1000.0, "median_price": 1000.0}
    pending = [
        (l1, benchmark, None),
        (l2, benchmark, None),
        (l3_bad, benchmark, None),
        (l4_short, benchmark, None),
    ]

    results, stats = evaluate_batch_and_save(db_session, pending, cfg)
    db_session.commit()

    # Only the 2 qualifying listings were sent, and both fit in 1 batch request
    assert len(batch_calls) == 1
    assert set(batch_calls[0]) == {l1.id, l2.id}
    assert stats == {
        "gemini_requests": 1,
        "gemini_evaluated": 2,
        "heuristic_evaluated": 2,
    }
    assert results[l1.id].model_used == "gemini-2.5-flash"
    assert results[l2.id].model_used == "gemini-2.5-flash"
    assert results[l3_bad.id].model_used == HEURISTIC_MODEL_NAME
    assert results[l4_short.id].model_used == HEURISTIC_MODEL_NAME

    # Cap enforcement: batch_size=1 and max_requests=1 -> only 1 Gemini call, rest stay heuristic
    cfg_capped = cfg.model_copy(
        update={"gemini_batch_size": 1, "gemini_max_requests_per_run": 1}
    )
    batch_calls.clear()
    results_capped, stats_capped = evaluate_batch_and_save(
        db_session, [(l1, benchmark, None), (l2, benchmark, None)], cfg_capped
    )
    assert len(batch_calls) == 1
    assert stats_capped == {
        "gemini_requests": 1,
        "gemini_evaluated": 1,
        "heuristic_evaluated": 1,
    }
    models_used = {results_capped[l1.id].model_used, results_capped[l2.id].model_used}
    assert models_used == {"gemini-2.5-flash", HEURISTIC_MODEL_NAME}


def test_evaluate_batch_and_save_falls_back_to_heuristic_on_error(
    db_session: Session,
    sample_raw_listing: RawListing,
    sample_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing, _, _ = upsert_listing(
        db_session,
        sample_raw_listing.model_copy(
            update={
                "external_id": "batch-err-1",
                "title": "Piso luminoso reformado junto a Metro Delicias",
                "description": "Exterior con ascensor y sin comision de agencia para larga estancia.",
            }
        ),
    )
    db_session.commit()

    def failing_batch(items, settings):
        raise RuntimeError("429 Quota exceeded")

    monkeypatch.setattr(
        "myrentmonitor.analysis.gemini_evaluator.evaluate_listings_gemini_batch",
        failing_batch,
    )

    cfg = sample_settings.model_copy(
        update={"gemini_api_key": "test-key", "gemini_prefilter_min_score": 40}
    )
    results, stats = evaluate_batch_and_save(
        db_session, [(listing, None, None)], cfg
    )
    assert stats["gemini_requests"] == 1
    assert stats["gemini_evaluated"] == 0
    assert stats["heuristic_evaluated"] == 1
    assert results[listing.id].model_used == HEURISTIC_MODEL_NAME


def test_refresh_price_vs_zone_without_ai(
    db_session: Session,
    sample_raw_listing: RawListing,
) -> None:
    listing, _, _ = upsert_listing(db_session, sample_raw_listing)
    existing = AIEvaluation(
        listing_id=listing.id,
        opportunity_score=85,
        is_seasonal=False,
        utilities_included=True,
        agency_fee_mentioned=False,
        price_vs_zone_pct=-5.0,
        summary="Evaluacion previa de Gemini.",
        model_used="gemini-2.5-flash",
    )
    db_session.add(existing)
    db_session.flush()

    listing.price = 900.0
    benchmark = {"zone": "Arganzuela", "avg_price": 1000.0, "median_price": 1000.0}
    updated = refresh_price_vs_zone_without_ai(db_session, existing, listing, benchmark)

    assert updated.model_used == "gemini-2.5-flash"
    assert updated.price_vs_zone_pct == pytest.approx(-10.0, abs=0.1)

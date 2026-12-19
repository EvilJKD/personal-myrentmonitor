"""End-to-end monitoring pipeline and demo data seeder for MyRentMonitor."""

from __future__ import annotations

import json
import logging
import random
from datetime import timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from myrentmonitor.analysis import (
    HEURISTIC_MODEL_NAME,
    compute_daily_zone_stats,
    evaluate_batch_and_save,
    get_zone_benchmark,
    refresh_price_vs_zone_without_ai,
)
from myrentmonitor.auth import SupabaseAuthClient
from myrentmonitor.config import SearchesConfig, Settings, get_settings, load_searches
from myrentmonitor.connectors import MockMadridConnector, get_enabled_connectors
from myrentmonitor.db import (
    _sync_canonical_listing_from_offers,
    get_or_create_user_profile,
    init_db,
    list_all_enabled_user_alerts,
    list_user_alerts,
    session_scope,
    upsert_listing,
)
from myrentmonitor.models import (
    AIEvaluation,
    Listing,
    ListingSourceOffer,
    PriceHistory,
    RawListing,
    TransitInfo,
    UserSearchAlert,
    ZoneDailyStat,
    utcnow,
)
from myrentmonitor.notifications import dispatch_alerts
from myrentmonitor.transit import (
    assess_listing_transit,
    load_or_fetch_madrid_transit_index,
)

logger = logging.getLogger(__name__)


def _load_searches_safe(config_path: str | Path) -> SearchesConfig:
    path = Path(config_path)
    if not path.exists():
        logger.warning(
            "Search configuration file %s not found; continuing with no profiles.",
            path,
        )
        return SearchesConfig(searches=[])
    return load_searches(path)


SNAPSHOT_CONNECTORS = {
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


def deactivate_stale_listings(
    session: Any,
    sources_with_results: set[str],
    stale_after_hours: int = 48,
) -> int:
    """Deactivate stale platform offers and mark listings inactive only when all offers expire."""
    eligible_sources = sources_with_results & SNAPSHOT_CONNECTORS
    if not eligible_sources:
        return 0

    now = utcnow()
    cutoff = now - timedelta(hours=stale_after_hours)
    affected_listing_ids: set[int] = set()

    stale_offers = (
        session.execute(
            select(ListingSourceOffer).where(
                ListingSourceOffer.is_active == True,  # noqa: E712
                ListingSourceOffer.source.in_(eligible_sources),
            )
        )
        .scalars()
        .all()
    )
    for offer in stale_offers:
        last_seen = offer.last_seen_at
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=timezone.utc)
        if last_seen < cutoff:
            offer.is_active = False
            affected_listing_ids.add(offer.listing_id)

    deactivated = 0
    if affected_listing_ids:
        session.flush()
        affected_listings = (
            session.execute(
                select(Listing)
                .where(Listing.id.in_(affected_listing_ids))
                .execution_options(populate_existing=True)
                .options(selectinload(Listing.source_offers))
            )
            .scalars()
            .unique()
            .all()
        )
        for item in affected_listings:
            active_offers = session.scalars(
                select(ListingSourceOffer.id).where(
                    ListingSourceOffer.listing_id == item.id,
                    ListingSourceOffer.is_active == True,  # noqa: E712
                )
            ).all()
            if active_offers:
                _sync_canonical_listing_from_offers(session, item, now)
            elif item.is_active:
                item.is_active = False
                deactivated += 1
        session.flush()

    # Legacy fallback for listings without source_offers rows
    active_legacy = (
        session.execute(
            select(Listing)
            .where(
                Listing.is_active == True,  # noqa: E712
                Listing.source.in_(eligible_sources),
            )
            .execution_options(populate_existing=True)
            .options(selectinload(Listing.source_offers))
        )
        .scalars()
        .unique()
        .all()
    )
    for item in active_legacy:
        if item.source_offers:
            continue
        last_seen = item.last_seen_at
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=timezone.utc)
        if last_seen < cutoff:
            item.is_active = False
            deactivated += 1

    return deactivated


def run_monitor_pipeline(
    settings: Settings | None = None,
    use_mock: bool = False,
    dry_run: bool = False,
    use_network_transit: bool = True,
    config_path: str = "config/searches.yaml",
) -> dict[str, int]:
    """Run one full fetch -> upsert -> transit -> trends -> AI -> alerts cycle.

    Returns a summary dictionary with counts:
    ``fetched``, ``new``, ``price_drops``, ``evaluated``, ``alerts_sent``.
    """
    cfg = settings or get_settings()
    engine = init_db(cfg.database_url)
    engine.dispose()

    searches_cfg = _load_searches_safe(config_path)
    enabled_profiles = [p for p in searches_cfg.searches if p.enabled]

    with session_scope(cfg.database_url) as session:
        user_fetch_profiles = [
            alert.to_search_profile()
            for alert, _ in list_all_enabled_user_alerts(session)
        ]
    fetch_profiles = [*enabled_profiles, *user_fetch_profiles]

    connectors = (
        [MockMadridConnector()]
        if use_mock
        else get_enabled_connectors(cfg, include_mock=False)
    )

    raw_listings: list[RawListing] = []
    for connector in connectors:
        try:
            items = connector.fetch(fetch_profiles, cfg)
            logger.info("Connector '%s' fetched %d listings.", connector.name, len(items))
            raw_listings.extend(items)
        except Exception as exc:
            logger.warning(
                "Connector '%s' failed during fetch: %s", connector.name, exc
            )

    summary: dict[str, int] = {
        "fetched": len(raw_listings),
        "new": 0,
        "price_drops": 0,
        "evaluated": 0,
        "gemini_requests": 0,
        "gemini_evaluated": 0,
        "heuristic_evaluated": 0,
        "alerts_sent": 0,
        "deactivated": 0,
    }

    with session_scope(cfg.database_url) as session:
        # 1. Upsert listings & track per-listing state within this run.
        processed: dict[int, dict[str, Any]] = {}
        sources_with_results: set[str] = set()
        for raw in raw_listings:
            sources_with_results.add(raw.source)
            listing, is_new, price_drop_pct = upsert_listing(session, raw)
            if is_new:
                summary["new"] += 1
            if price_drop_pct is not None and price_drop_pct > 0:
                summary["price_drops"] += 1

            entry = processed.get(listing.id)
            if entry is None:
                processed[listing.id] = {
                    "listing": listing,
                    "is_new": is_new,
                    "price_drop_pct": price_drop_pct,
                }
            else:
                entry["is_new"] = entry["is_new"] or is_new
                if price_drop_pct is not None and (
                    entry["price_drop_pct"] is None
                    or price_drop_pct > entry["price_drop_pct"]
                ):
                    entry["price_drop_pct"] = price_drop_pct

        # 1b. Deactivate listings from snapshot connectors that disappeared >48h ago.
        if not use_mock:
            summary["deactivated"] = deactivate_stale_listings(
                session, sources_with_results
            )

        # 2. Assess transit in O(1) using a single cached Madrid regional network snapshot.
        transit_by_listing: dict[int, TransitInfo] = {}
        pending_transit_ids: list[int] = []
        for listing_id, entry in processed.items():
            existing_transit = session.execute(
                select(TransitInfo).where(TransitInfo.listing_id == listing_id)
            ).scalar_one_or_none()
            if entry["is_new"] or existing_transit is None:
                pending_transit_ids.append(listing_id)
            else:
                transit_by_listing[listing_id] = existing_transit

        if pending_transit_ids:
            network_index = load_or_fetch_madrid_transit_index(
                session, cfg, use_network=use_network_transit
            )
            # Never fall back to N+1 per-listing Overpass calls if all mirrors failed.
            allow_per_listing_network = False
            for listing_id in pending_transit_ids:
                listing: Listing = processed[listing_id]["listing"]
                transit_by_listing[listing_id] = assess_listing_transit(
                    session,
                    listing,
                    cfg,
                    use_network=allow_per_listing_network,
                    network_index=network_index,
                )

        # 3. Recompute daily zone stats before AI benchmarking.
        compute_daily_zone_stats(session)

        # 4. Evaluate listings that are new, had a significant price drop, or lack AIEvaluation.
        eval_by_listing: dict[int, AIEvaluation | None] = {}
        pending_eval_items: list[tuple[Listing, dict[str, Any] | None, TransitInfo | None]] = []

        for listing_id, entry in processed.items():
            listing = entry["listing"]
            existing_eval = session.execute(
                select(AIEvaluation).where(AIEvaluation.listing_id == listing_id)
            ).scalar_one_or_none()
            price_drop_pct = entry["price_drop_pct"]

            if existing_eval is not None and not entry["is_new"]:
                if price_drop_pct is None:
                    eval_by_listing[listing_id] = existing_eval
                    continue
                if existing_eval.model_used != HEURISTIC_MODEL_NAME and price_drop_pct < 5.0:
                    benchmark = get_zone_benchmark(
                        session, listing.zone, listing.property_type
                    )
                    eval_by_listing[listing_id] = refresh_price_vs_zone_without_ai(
                        session, existing_eval, listing, benchmark
                    )
                    continue

            benchmark = get_zone_benchmark(
                session, listing.zone, listing.property_type
            )
            pending_eval_items.append(
                (listing, benchmark, transit_by_listing.get(listing_id))
            )

        if pending_eval_items:
            batch_evals, batch_stats = evaluate_batch_and_save(
                session,
                pending_eval_items,
                cfg,
                profiles=fetch_profiles,
            )
            eval_by_listing.update(batch_evals)
            summary["evaluated"] += len(batch_evals)
            summary["gemini_requests"] += batch_stats["gemini_requests"]
            summary["gemini_evaluated"] += batch_stats["gemini_evaluated"]
            summary["heuristic_evaluated"] += batch_stats["heuristic_evaluated"]

        # 5. Dispatch deduplicated alerts for per-user alerts and global YAML fallback profiles.
        enabled_user_alerts = list_all_enabled_user_alerts(session)
        for listing_id, entry in processed.items():
            listing = entry["listing"]
            price_drop_pct = entry["price_drop_pct"]
            if not entry["is_new"] and price_drop_pct is None:
                continue

            evaluation = eval_by_listing.get(listing_id)
            transit = transit_by_listing.get(listing_id)

            for user_alert, user_profile in enabled_user_alerts:
                sent = dispatch_alerts(
                    session=session,
                    listing=listing,
                    evaluation=evaluation,
                    transit=transit,
                    profiles=[user_alert.to_search_profile()],
                    settings=cfg,
                    price_drop_pct=price_drop_pct,
                    dry_run=dry_run,
                    user_profile=user_profile,
                )
                summary["alerts_sent"] += len(sent)

            if enabled_profiles:
                sent = dispatch_alerts(
                    session=session,
                    listing=listing,
                    evaluation=evaluation,
                    transit=transit,
                    profiles=enabled_profiles,
                    settings=cfg,
                    price_drop_pct=price_drop_pct,
                    dry_run=dry_run,
                )
                summary["alerts_sent"] += len(sent)

    return summary


def seed_demo_data(
    settings: Settings | None = None,
    config_path: str = "config/searches.yaml",
) -> dict[str, int]:
    """Populate the database with realistic Madrid demo listings and 14-day history.

    Runs the pipeline in offline mock mode, then synthesizes 14 days of
    ``ZoneDailyStat`` rows and several historical ``PriceHistory`` price drops
    so all Streamlit tabs (trends, map, price drops) are rich immediately.
    Safe to run multiple times without creating duplicate history rows.
    """
    cfg = settings or get_settings()
    summary = run_monitor_pipeline(
        settings=cfg,
        use_mock=True,
        dry_run=True,
        use_network_transit=False,
        config_path=config_path,
    )

    rng = random.Random(42)
    now = utcnow()
    today = now.date()

    historical_stats_added = 0
    historical_drops_added = 0

    with session_scope(cfg.database_url) as session:
        # 1. Synthesize 14 days of historical ZoneDailyStat trends per (zone, property_type).
        today_stats = session.execute(
            select(ZoneDailyStat).where(ZoneDailyStat.stat_date == today)
        ).scalars().all()

        for stat in today_stats:
            for days_ago in range(1, 15):
                past_date = today - timedelta(days=days_ago)
                exists = session.execute(
                    select(ZoneDailyStat.id).where(
                        ZoneDailyStat.stat_date == past_date,
                        ZoneDailyStat.zone == stat.zone,
                        ZoneDailyStat.property_type == stat.property_type,
                    )
                ).scalar_one_or_none()
                if exists is not None:
                    continue

                # Gentle realistic drift over the past two weeks (-2.5% to +3.5%).
                drift = 1.0 + (days_ago * 0.0012) + rng.uniform(-0.022, 0.025)
                past_avg = round(stat.avg_price * drift, 2)
                past_median = round(stat.median_price * drift, 2)
                past_avg_ppsqm = (
                    round(stat.avg_price_per_sqm * drift, 2)
                    if stat.avg_price_per_sqm is not None
                    else None
                )
                past_median_ppsqm = (
                    round(stat.median_price_per_sqm * drift, 2)
                    if stat.median_price_per_sqm is not None
                    else None
                )
                past_count = max(1, stat.listing_count + rng.randint(-1, 2))

                session.add(
                    ZoneDailyStat(
                        stat_date=past_date,
                        zone=stat.zone,
                        property_type=stat.property_type,
                        listing_count=past_count,
                        avg_price=past_avg,
                        median_price=past_median,
                        avg_price_per_sqm=past_avg_ppsqm,
                        median_price_per_sqm=past_median_ppsqm,
                    )
                )
                historical_stats_added += 1

        # 2. Synthesize realistic historical PriceHistory drops for a subset of listings.
        listings = session.execute(
            select(Listing)
            .where(Listing.is_active.is_(True))
            .order_by(Listing.id.asc())
        ).scalars().all()

        # Select up to 6 listings spread across the catalog for synthetic price drops.
        drop_specs = [
            (0, [(12, 1.12), (5, 1.05)]),
            (2, [(10, 1.09)]),
            (5, [(13, 1.14), (6, 1.07)]),
            (8, [(9, 1.08)]),
            (11, [(11, 1.11), (4, 1.05)]),
            (14, [(8, 1.10)]),
        ]

        for idx, steps in drop_specs:
            if idx >= len(listings):
                continue
            listing = listings[idx]
            existing_history = session.execute(
                select(PriceHistory)
                .where(PriceHistory.listing_id == listing.id)
                .order_by(PriceHistory.recorded_at.asc())
            ).scalars().all()

            if len(existing_history) > 1:
                continue

            earliest_ts = listing.first_seen_at
            if earliest_ts is not None and earliest_ts.tzinfo is None:
                earliest_ts = earliest_ts.replace(tzinfo=timezone.utc)
            for days_ago, multiplier in steps:
                hist_price = round((listing.price * multiplier) / 5.0) * 5.0
                if hist_price <= listing.price:
                    hist_price = listing.price + 25.0
                hist_ppsqm = (
                    round(hist_price / listing.size_sqm, 2)
                    if listing.size_sqm and listing.size_sqm > 0
                    else None
                )
                hist_ts = now - timedelta(days=days_ago)
                session.add(
                    PriceHistory(
                        listing_id=listing.id,
                        price=hist_price,
                        price_per_sqm=hist_ppsqm,
                        recorded_at=hist_ts,
                    )
                )
                if earliest_ts is None or hist_ts < earliest_ts:
                    earliest_ts = hist_ts

            if earliest_ts is not None:
                listing.first_seen_at = earliest_ts
            historical_drops_added += 1

        # 3. Seed a default demo user and 2 realistic per-user alerts if absent.
        demo_alerts_added = 0
        demo_auth = SupabaseAuthClient.local_sign_in(
            "demo@myrentmonitor.local",
            display_name="Usuario Demo Madrid",
        )
        demo_profile = get_or_create_user_profile(
            session,
            user_id=demo_auth.id,
            email=demo_auth.email,
            display_name=demo_auth.display_name,
        )

        if not list_user_alerts(session, demo_profile.id):
            demo_alerts = [
                UserSearchAlert(
                    user_id=demo_profile.id,
                    name="Habitación con baño privado y buen metro",
                    enabled=True,
                    zones_json=json.dumps(
                        ["Centro", "Arganzuela", "Chamberí", "Tetuán", "Moncloa-Aravaca"]
                    ),
                    property_types_json=json.dumps(["room"]),
                    min_price=None,
                    max_price=700.0,
                    min_sqm=12.0,
                    min_opportunity_score=65,
                    min_transit_score=70,
                    exclude_seasonal=True,
                    living_arrangement="shared",
                    max_roommates=3,
                    private_bathroom_only=True,
                    terrace_only=False,
                    elevator_only=False,
                    furnished_only=True,
                    utilities_included_only=False,
                    notify_on_price_drop_pct=5.0,
                    channels_json=json.dumps(["telegram"]),
                ),
                UserSearchAlert(
                    user_id=demo_profile.id,
                    name="Piso completo 1-2 hab con terraza",
                    enabled=True,
                    zones_json=json.dumps(
                        [
                            "Arganzuela",
                            "Retiro",
                            "Chamartín",
                            "Chamberí",
                            "Salamanca",
                            "Carabanchel",
                            "Getafe",
                        ]
                    ),
                    property_types_json=json.dumps(["1br", "2br"]),
                    min_price=None,
                    max_price=1550.0,
                    min_sqm=45.0,
                    min_opportunity_score=65,
                    min_transit_score=60,
                    exclude_seasonal=True,
                    living_arrangement="entire_place",
                    max_roommates=None,
                    private_bathroom_only=False,
                    terrace_only=True,
                    elevator_only=True,
                    furnished_only=False,
                    utilities_included_only=False,
                    notify_on_price_drop_pct=5.0,
                    channels_json=json.dumps(["telegram"]),
                ),
            ]
            session.add_all(demo_alerts)
            demo_alerts_added = len(demo_alerts)

        session.flush()

    summary["historical_stats_added"] = historical_stats_added
    summary["historical_price_drops_added"] = historical_drops_added
    summary["demo_alerts_added"] = demo_alerts_added
    return summary

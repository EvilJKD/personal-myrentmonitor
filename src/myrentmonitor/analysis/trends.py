"""Market trend aggregation and zone price benchmarking."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from statistics import mean, median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from myrentmonitor.models import Listing, ZoneDailyStat, utcnow


def compute_daily_zone_stats(
    session: Session, target_date: date | None = None
) -> list[ZoneDailyStat]:
    """Aggregate active listings by (zone, property_type) and upsert ZoneDailyStat rows."""
    stat_date = target_date or utcnow().date()

    stmt = select(Listing).where(Listing.is_active.is_(True))
    active_listings = session.execute(stmt).scalars().all()

    grouped: dict[tuple[str, str], list[Listing]] = defaultdict(list)
    for listing in active_listings:
        grouped[(listing.zone, listing.property_type)].append(listing)

    results: list[ZoneDailyStat] = []
    for (zone, property_type) in sorted(grouped.keys()):
        group = grouped[(zone, property_type)]
        prices = [item.price for item in group if item.price is not None and item.price > 0]
        if not prices:
            continue

        ppsqm_values: list[float] = []
        for item in group:
            if item.price_per_sqm is not None and item.price_per_sqm > 0:
                ppsqm_values.append(item.price_per_sqm)
            elif item.size_sqm is not None and item.size_sqm > 0 and item.price > 0:
                ppsqm_values.append(item.price / item.size_sqm)

        avg_price = round(mean(prices), 2)
        median_price = round(median(prices), 2)
        avg_ppsqm = round(mean(ppsqm_values), 2) if ppsqm_values else None
        median_ppsqm = round(median(ppsqm_values), 2) if ppsqm_values else None

        existing = session.execute(
            select(ZoneDailyStat).where(
                ZoneDailyStat.stat_date == stat_date,
                ZoneDailyStat.zone == zone,
                ZoneDailyStat.property_type == property_type,
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.listing_count = len(prices)
            existing.avg_price = avg_price
            existing.median_price = median_price
            existing.avg_price_per_sqm = avg_ppsqm
            existing.median_price_per_sqm = median_ppsqm
            stat = existing
        else:
            stat = ZoneDailyStat(
                stat_date=stat_date,
                zone=zone,
                property_type=property_type,
                listing_count=len(prices),
                avg_price=avg_price,
                median_price=median_price,
                avg_price_per_sqm=avg_ppsqm,
                median_price_per_sqm=median_ppsqm,
            )
            session.add(stat)

        results.append(stat)

    session.flush()
    return results


def get_zone_benchmark(
    session: Session, zone: str, property_type: str
) -> dict[str, Any] | None:
    """Return the latest daily benchmark metrics for a zone and property type."""
    normalized_zone = zone.strip().lower()
    normalized_type = property_type.strip().lower()

    stmt = (
        select(ZoneDailyStat)
        .where(
            func.lower(ZoneDailyStat.zone) == normalized_zone,
            func.lower(ZoneDailyStat.property_type) == normalized_type,
        )
        .order_by(ZoneDailyStat.stat_date.desc())
        .limit(1)
    )
    stat = session.execute(stmt).scalar_one_or_none()
    if stat is None:
        return None

    return {
        "stat_date": stat.stat_date,
        "zone": stat.zone,
        "property_type": stat.property_type,
        "listing_count": stat.listing_count,
        "avg_price": stat.avg_price,
        "median_price": stat.median_price,
        "avg_price_per_sqm": stat.avg_price_per_sqm,
        "median_price_per_sqm": stat.median_price_per_sqm,
    }


def compute_price_vs_zone_pct(
    listing: Listing, benchmark: dict[str, Any] | None
) -> float | None:
    """Compute percentage difference vs zone average (negative means cheaper than average)."""
    if not benchmark:
        return None

    avg_price = benchmark.get("avg_price")
    if avg_price is not None and avg_price > 0 and listing.price is not None:
        return round(((listing.price - avg_price) / avg_price) * 100.0, 1)

    avg_ppsqm = benchmark.get("avg_price_per_sqm")
    listing_ppsqm = listing.price_per_sqm
    if listing_ppsqm is None and listing.size_sqm and listing.size_sqm > 0:
        listing_ppsqm = listing.price / listing.size_sqm

    if avg_ppsqm is not None and avg_ppsqm > 0 and listing_ppsqm is not None:
        return round(((listing_ppsqm - avg_ppsqm) / avg_ppsqm) * 100.0, 1)

    return None

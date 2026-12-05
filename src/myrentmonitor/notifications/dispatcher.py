"""Search profile matching and deduplicated multi-channel alert dispatching."""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from myrentmonitor.config import SearchProfile, Settings
from myrentmonitor.models import (
    AIEvaluation,
    Listing,
    SentAlert,
    TransitInfo,
    UserProfile,
    utcnow,
)
from myrentmonitor.notifications.email_notifier import format_email_html, send_email
from myrentmonitor.notifications.telegram import (
    format_telegram_message,
    send_telegram_message,
)

logger = logging.getLogger(__name__)


def matches_search_profile(
    listing: Listing,
    evaluation: AIEvaluation | None,
    transit: TransitInfo | None,
    profile: SearchProfile,
) -> bool:
    """Check whether a listing satisfies all filter thresholds of a SearchProfile."""
    if not profile.enabled or not listing.is_active:
        return False

    if profile.zones:
        allowed_zones = {z.strip().lower() for z in profile.zones if z.strip()}
        listing_zone = (listing.zone or "").strip().lower()
        listing_muni = (listing.municipality or "").strip().lower()
        if listing_zone not in allowed_zones and listing_muni not in allowed_zones:
            return False

    if profile.property_types and listing.property_type not in profile.property_types:
        return False

    if profile.max_price is not None and listing.price > profile.max_price:
        return False

    if profile.min_price is not None and listing.price < profile.min_price:
        return False

    if profile.min_sqm is not None:
        if listing.size_sqm is None or listing.size_sqm < profile.min_sqm:
            return False

    is_shared_listing = listing.is_shared is True or listing.property_type == "room"
    if profile.living_arrangement == "entire_place" and is_shared_listing:
        return False
    if profile.living_arrangement == "shared" and not is_shared_listing:
        return False

    if (
        profile.max_roommates is not None
        and listing.max_roommates is not None
        and listing.max_roommates > profile.max_roommates
    ):
        return False

    if profile.private_bathroom_only and listing.has_private_bathroom is not True:
        return False

    if profile.terrace_only and listing.has_terrace is not True:
        return False

    if profile.elevator_only and listing.has_elevator is not True:
        return False

    if profile.furnished_only and listing.is_furnished is not True:
        return False

    if profile.utilities_included_only and (
        evaluation is None or evaluation.utilities_included is not True
    ):
        return False

    if evaluation is not None:
        if profile.exclude_seasonal and evaluation.is_seasonal:
            return False
        if evaluation.opportunity_score < profile.min_opportunity_score:
            return False
    elif profile.min_opportunity_score > 0:
        return False

    if transit is not None:
        if transit.transit_score < profile.min_transit_score:
            return False
    elif profile.min_transit_score > 0:
        return False

    return True


def _already_sent(
    session: Session,
    listing_id: int,
    search_id: str,
    channel: str,
    alert_type: str,
    user_id: str | None = None,
) -> bool:
    user_filter = (
        SentAlert.user_id == user_id
        if user_id is not None
        else SentAlert.user_id.is_(None)
    )
    stmt = (
        select(SentAlert.id)
        .where(
            SentAlert.listing_id == listing_id,
            SentAlert.search_id == search_id,
            SentAlert.channel == channel,
            SentAlert.alert_type == alert_type,
            user_filter,
        )
        .limit(1)
    )
    return session.execute(stmt).scalar_one_or_none() is not None


def dispatch_alerts(
    session: Session,
    listing: Listing,
    evaluation: AIEvaluation | None,
    transit: TransitInfo | None,
    profiles: list[SearchProfile],
    settings: Settings,
    price_drop_pct: float | None = None,
    dry_run: bool = False,
    user_profile: UserProfile | None = None,
) -> list[SentAlert]:
    """Match a listing against search profiles and dispatch deduplicated alerts."""
    sent_records: list[SentAlert] = []
    user_id = user_profile.id if user_profile is not None else None

    for profile in profiles:
        if not matches_search_profile(listing, evaluation, transit, profile):
            continue

        if price_drop_pct is not None:
            if price_drop_pct <= 0 or price_drop_pct < profile.notify_on_price_drop_pct:
                continue
            alert_type = "price_drop"
        else:
            alert_type = "new_listing"

        for channel in profile.channels:
            if _already_sent(
                session, listing.id, profile.id, channel, alert_type, user_id=user_id
            ):
                continue

            if dry_run:
                if channel == "telegram":
                    _ = format_telegram_message(
                        listing, evaluation, transit, alert_type, price_drop_pct
                    )
                elif channel == "email":
                    _ = format_email_html(
                        listing, evaluation, transit, alert_type, price_drop_pct
                    )
                logger.info(
                    "[DRY-RUN] Would send %s %s alert for listing %s (profile=%s, user=%s)",
                    channel,
                    alert_type,
                    listing.id,
                    profile.id,
                    user_id,
                )
                sent_records.append(
                    SentAlert(
                        listing_id=listing.id,
                        user_id=user_id,
                        search_id=profile.id,
                        channel=channel,
                        alert_type=alert_type,
                        sent_at=utcnow(),
                    )
                )
                continue

            delivered = False
            if channel == "telegram":
                target_chat_id = (
                    (user_profile.telegram_chat_id or "").strip()
                    or settings.telegram_chat_id
                    if user_profile is not None
                    else settings.telegram_chat_id
                )
                if settings.telegram_bot_token and target_chat_id:
                    html_text = format_telegram_message(
                        listing, evaluation, transit, alert_type, price_drop_pct
                    )
                    delivered = send_telegram_message(
                        settings.telegram_bot_token,
                        target_chat_id,
                        html_text,
                    )
                else:
                    logger.debug(
                        "Skipping Telegram alert for listing %s: credentials not configured.",
                        listing.id,
                    )
            elif channel == "email":
                target_email = (
                    (user_profile.notification_email or "").strip()
                    or (user_profile.email or "").strip()
                    or settings.email_to
                    if user_profile is not None
                    else settings.email_to
                )
                email_settings = (
                    settings.model_copy(update={"email_to": target_email})
                    if target_email != settings.email_to
                    else settings
                )
                subject, html_body = format_email_html(
                    listing, evaluation, transit, alert_type, price_drop_pct
                )
                delivered = send_email(email_settings, subject, html_body)

            if delivered:
                alert = SentAlert(
                    listing_id=listing.id,
                    user_id=user_id,
                    search_id=profile.id,
                    channel=channel,
                    alert_type=alert_type,
                    sent_at=utcnow(),
                )
                session.add(alert)
                sent_records.append(alert)

    if not dry_run and sent_records:
        session.flush()

    return sent_records

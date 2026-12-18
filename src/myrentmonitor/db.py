"""Database engine, session management, initialization, and listing upsert."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from myrentmonitor.config import get_settings
from myrentmonitor.dedup import find_duplicate_listing
from myrentmonitor.models import (
    Base,
    Listing,
    ListingSourceOffer,
    PriceHistory,
    RawListing,
    UserProfile,
    UserSavedListing,
    UserSearchAlert,
    compute_fingerprint,
    utcnow,
)


def normalize_database_url(database_url: str) -> str:
    """Normalize PostgreSQL URLs to use the psycopg v3 SQLAlchemy driver."""
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url[len("postgres://") :]
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url[len("postgresql://") :]
    return database_url


def get_engine(database_url: str | None = None) -> Engine:
    """Create a SQLAlchemy Engine for PostgreSQL or SQLite."""
    raw_url = database_url or get_settings().database_url
    url_str = normalize_database_url(raw_url)
    parsed = make_url(url_str)

    if parsed.get_backend_name() == "sqlite":
        db_path = parsed.database
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            url_str,
            connect_args={"check_same_thread": False},
            future=True,
        )

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        return engine

    return create_engine(url_str, pool_pre_ping=True, future=True)


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a configured SQLAlchemy session factory bound to `engine`."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def session_scope(database_url: str | None = None) -> Iterator[Session]:
    """Provide a transactional database session scope."""
    engine = get_engine(database_url)
    session_factory = get_session_factory(engine)
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        engine.dispose()


_MIGRATION_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "listings": [
        ("image_urls_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("is_shared", "BOOLEAN"),
        ("max_roommates", "INTEGER"),
        ("has_private_bathroom", "BOOLEAN"),
        ("has_terrace", "BOOLEAN"),
        ("available_from", "DATE"),
    ],
    "sent_alerts": [
        ("user_id", "VARCHAR(64)"),
    ],
    "user_profiles": [
        ("phone_number", "VARCHAR(40)"),
        ("telegram_username", "VARCHAR(80)"),
        ("monthly_budget", "FLOAT"),
    ],
}


def _ensure_columns(engine: Engine) -> None:
    """Idempotently add any missing v2 columns to existing tables."""
    inspector = inspect(engine)
    statements: list[str] = []

    for table_name, columns in _MIGRATION_COLUMNS.items():
        if not inspector.has_table(table_name):
            continue
        existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
        for col_name, col_ddl in columns:
            if col_name not in existing_cols:
                statements.append(
                    f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"
                )
                if table_name == "sent_alerts" and col_name == "user_id":
                    statements.append(
                        "CREATE INDEX IF NOT EXISTS ix_sent_alerts_user_id "
                        "ON sent_alerts (user_id)"
                    )

    if statements:
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))


def init_db(database_url: str | None = None) -> Engine:
    """Create all database tables and apply idempotent column migrations."""
    engine = get_engine(database_url)
    Base.metadata.create_all(engine)
    _ensure_columns(engine)
    return engine


def _calc_price_per_sqm(price: float, size_sqm: float | None) -> float | None:
    if size_sqm is not None and size_sqm > 0:
        return round(price / size_sqm, 2)
    return None


def _sync_canonical_listing_from_offers(
    session: Session,
    listing: Listing,
    now: datetime,
) -> float | None:
    """Update canonical price/source/url from the cheapest active offer and log price changes."""
    offers = list(
        session.scalars(
            select(ListingSourceOffer).where(ListingSourceOffer.listing_id == listing.id)
        ).all()
    )
    if not offers:
        return None

    active_offers = [o for o in offers if o.is_active]
    pool = active_offers if active_offers else offers
    best = min(pool, key=lambda o: (o.price, o.first_seen_at, o.id))

    old_price = listing.price
    new_price = best.price
    effective_ppsqm = _calc_price_per_sqm(new_price, listing.size_sqm)
    price_drop_pct: float | None = None

    if abs(new_price - old_price) > 1e-6:
        if new_price < old_price and old_price > 0:
            price_drop_pct = round(((old_price - new_price) / old_price) * 100.0, 2)
        session.add(
            PriceHistory(
                listing_id=listing.id,
                price=new_price,
                price_per_sqm=effective_ppsqm,
                recorded_at=now,
            )
        )

    listing.price = new_price
    listing.price_per_sqm = effective_ppsqm
    listing.source = best.source
    listing.external_id = best.external_id
    listing.url = best.url
    listing.is_active = bool(active_offers)
    return price_drop_pct


def _merge_image_urls(existing_json: str, incoming: list[str], limit: int = 8) -> list[str]:
    try:
        current = json.loads(existing_json or "[]")
        if not isinstance(current, list):
            current = []
    except (json.JSONDecodeError, TypeError):
        current = []
    merged: list[str] = []
    seen: set[str] = set()
    for url in [*current, *incoming]:
        if isinstance(url, str):
            clean = url.strip()
            if clean and clean not in seen:
                seen.add(clean)
                merged.append(clean)
                if len(merged) >= limit:
                    break
    return merged


def upsert_listing(
    session: Session, raw: RawListing
) -> tuple[Listing, bool, float | None]:
    """Insert or update a listing and its per-platform offer, keeping the lowest price.

    Returns:
        (listing, is_new, price_drop_pct) where `price_drop_pct` is a positive
        percentage (e.g. `8.5` for an 8.5% drop) if the canonical price decreased, else `None`.
    """
    now = utcnow()
    fingerprint = compute_fingerprint(raw)
    price_per_sqm = _calc_price_per_sqm(raw.price, raw.size_sqm)

    existing: Listing | None = None
    match_confidence = 1.0
    match_reason = "same_source_id"

    matched_offer = session.scalar(
        select(ListingSourceOffer).where(
            ListingSourceOffer.source == raw.source,
            ListingSourceOffer.external_id == raw.external_id,
        )
    )
    if matched_offer is not None:
        existing = session.get(Listing, matched_offer.listing_id)

    if existing is None:
        existing = session.scalar(
            select(Listing).where(Listing.fingerprint == fingerprint)
        )
        if existing is not None:
            match_confidence = 1.0
            match_reason = "exact_fingerprint"

    if existing is None:
        existing = session.scalar(
            select(Listing).where(
                Listing.source == raw.source,
                Listing.external_id == raw.external_id,
            )
        )

    if existing is None:
        fuzzy_match = find_duplicate_listing(session, raw)
        if fuzzy_match is not None:
            existing, match_confidence, match_reason = fuzzy_match

    if existing is None:
        listing = Listing(
            external_id=raw.external_id,
            source=raw.source,
            fingerprint=fingerprint,
            url=raw.url,
            title=raw.title,
            description=raw.description,
            property_type=raw.property_type,
            zone=raw.zone,
            municipality=raw.municipality,
            address=raw.address,
            latitude=raw.latitude,
            longitude=raw.longitude,
            price=raw.price,
            size_sqm=raw.size_sqm,
            price_per_sqm=price_per_sqm,
            rooms=raw.rooms,
            bathrooms=raw.bathrooms,
            floor=raw.floor,
            has_elevator=raw.has_elevator,
            is_furnished=raw.is_furnished,
            image_urls_json=json.dumps(raw.image_urls[:8]),
            is_shared=raw.is_shared,
            max_roommates=raw.max_roommates,
            has_private_bathroom=raw.has_private_bathroom,
            has_terrace=raw.has_terrace,
            available_from=raw.available_from,
            is_active=True,
            first_seen_at=now,
            last_seen_at=now,
        )
        session.add(listing)
        session.flush()

        session.add(
            ListingSourceOffer(
                listing_id=listing.id,
                source=raw.source,
                external_id=raw.external_id,
                url=raw.url,
                title=raw.title,
                price=raw.price,
                available_from=raw.available_from,
                is_active=True,
                match_confidence=1.0,
                match_reason="primary",
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        session.add(
            PriceHistory(
                listing_id=listing.id,
                price=raw.price,
                price_per_sqm=price_per_sqm,
                recorded_at=now,
            )
        )
        session.flush()
        session.expire(listing, ["source_offers"])
        return listing, True, None

    # Backfill original offer for legacy rows created before ListingSourceOffer existed
    existing_offers_count = len(
        session.scalars(
            select(ListingSourceOffer.id).where(
                ListingSourceOffer.listing_id == existing.id
            )
        ).all()
    )
    if existing_offers_count == 0 and (
        existing.source != raw.source or existing.external_id != raw.external_id
    ):
        session.add(
            ListingSourceOffer(
                listing_id=existing.id,
                source=existing.source,
                external_id=existing.external_id,
                url=existing.url,
                title=existing.title,
                price=existing.price,
                available_from=existing.available_from,
                is_active=existing.is_active,
                match_confidence=1.0,
                match_reason="legacy_backfill",
                first_seen_at=existing.first_seen_at,
                last_seen_at=existing.last_seen_at,
            )
        )
        session.flush()

    same_canonical_source = (
        existing.source == raw.source and existing.external_id == raw.external_id
    )

    if matched_offer is None:
        matched_offer = session.scalar(
            select(ListingSourceOffer).where(
                ListingSourceOffer.source == raw.source,
                ListingSourceOffer.external_id == raw.external_id,
            )
        )

    if matched_offer is None:
        session.add(
            ListingSourceOffer(
                listing_id=existing.id,
                source=raw.source,
                external_id=raw.external_id,
                url=raw.url,
                title=raw.title,
                price=raw.price,
                available_from=raw.available_from,
                is_active=True,
                match_confidence=match_confidence,
                match_reason=match_reason,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    else:
        matched_offer.listing_id = existing.id
        matched_offer.url = raw.url
        matched_offer.title = raw.title
        matched_offer.price = raw.price
        if raw.available_from is not None:
            matched_offer.available_from = raw.available_from
        matched_offer.is_active = True
        matched_offer.last_seen_at = now
        if matched_offer.match_reason in (None, ""):
            matched_offer.match_confidence = match_confidence
            matched_offer.match_reason = match_reason

    session.flush()

    # Merge / enrich metadata on canonical Listing
    if same_canonical_source:
        existing.title = raw.title
        if raw.description:
            existing.description = raw.description
        existing.property_type = raw.property_type
        existing.zone = raw.zone
        existing.municipality = raw.municipality
    else:
        if raw.description and (
            not existing.description or len(raw.description) > len(existing.description)
        ):
            existing.description = raw.description

    if raw.address is not None and (same_canonical_source or not existing.address):
        existing.address = raw.address
    if raw.latitude is not None and (same_canonical_source or existing.latitude is None):
        existing.latitude = raw.latitude
    if raw.longitude is not None and (same_canonical_source or existing.longitude is None):
        existing.longitude = raw.longitude
    if raw.size_sqm is not None and (same_canonical_source or existing.size_sqm is None):
        existing.size_sqm = raw.size_sqm
    if raw.rooms is not None and (same_canonical_source or existing.rooms is None):
        existing.rooms = raw.rooms
    if raw.bathrooms is not None and (same_canonical_source or existing.bathrooms is None):
        existing.bathrooms = raw.bathrooms
    if raw.floor is not None and (same_canonical_source or existing.floor is None):
        existing.floor = raw.floor
    if raw.has_elevator is not None and (same_canonical_source or existing.has_elevator is None):
        existing.has_elevator = raw.has_elevator
    if raw.is_furnished is not None and (same_canonical_source or existing.is_furnished is None):
        existing.is_furnished = raw.is_furnished
    if raw.image_urls:
        if same_canonical_source:
            existing.image_urls_json = json.dumps(raw.image_urls[:8])
        else:
            existing.image_urls_json = json.dumps(
                _merge_image_urls(existing.image_urls_json, raw.image_urls)
            )
    if raw.is_shared is not None and (same_canonical_source or existing.is_shared is None):
        existing.is_shared = raw.is_shared
    if raw.max_roommates is not None and (same_canonical_source or existing.max_roommates is None):
        existing.max_roommates = raw.max_roommates
    if raw.has_private_bathroom is not None and (
        same_canonical_source or existing.has_private_bathroom is None
    ):
        existing.has_private_bathroom = raw.has_private_bathroom
    if raw.has_terrace is not None and (same_canonical_source or existing.has_terrace is None):
        existing.has_terrace = raw.has_terrace
    if raw.available_from is not None and (
        same_canonical_source
        or existing.available_from is None
        or raw.available_from < existing.available_from
    ):
        existing.available_from = raw.available_from

    existing.last_seen_at = now
    price_drop_pct = _sync_canonical_listing_from_offers(session, existing, now)
    session.flush()
    session.expire(existing, ["source_offers"])
    return existing, False, price_drop_pct


def get_or_create_user_profile(
    session: Session,
    user_id: str,
    email: str,
    display_name: str | None = None,
    phone_number: str | None = None,
    telegram_username: str | None = None,
    telegram_chat_id: str | None = None,
    notification_email: str | None = None,
    monthly_budget: float | None = None,
) -> UserProfile:
    """Fetch an existing UserProfile by ID or email, creating one if absent."""
    normalized_email = email.strip().lower()
    profile = session.get(UserProfile, user_id)
    if profile is None:
        profile = session.scalar(
            select(UserProfile).where(UserProfile.email == normalized_email)
        )

    if profile is not None:
        changed = False
        if display_name and not profile.display_name:
            profile.display_name = display_name.strip()
            changed = True
        if phone_number and not profile.phone_number:
            profile.phone_number = phone_number.strip()
            changed = True
        if telegram_username and not profile.telegram_username:
            profile.telegram_username = telegram_username.strip().lstrip("@")
            changed = True
        if telegram_chat_id and not profile.telegram_chat_id:
            profile.telegram_chat_id = telegram_chat_id.strip()
            changed = True
        if notification_email and not profile.notification_email:
            profile.notification_email = notification_email.strip().lower()
            changed = True
        if monthly_budget is not None and profile.monthly_budget is None:
            profile.monthly_budget = float(monthly_budget) if monthly_budget > 0 else None
            changed = True
        if changed:
            session.flush()
        return profile

    profile = UserProfile(
        id=user_id,
        email=normalized_email,
        display_name=display_name.strip() if display_name and display_name.strip() else None,
        phone_number=phone_number.strip() if phone_number and phone_number.strip() else None,
        telegram_username=(
            telegram_username.strip().lstrip("@")
            if telegram_username and telegram_username.strip()
            else None
        ),
        telegram_chat_id=(
            telegram_chat_id.strip()
            if telegram_chat_id and telegram_chat_id.strip()
            else None
        ),
        notification_email=(
            notification_email.strip().lower()
            if notification_email and notification_email.strip()
            else normalized_email
        ),
        monthly_budget=(
            float(monthly_budget)
            if monthly_budget is not None and monthly_budget > 0
            else None
        ),
    )
    session.add(profile)
    session.flush()
    return profile


def update_user_profile(
    session: Session,
    user_id: str,
    *,
    display_name: str | None = None,
    phone_number: str | None = None,
    telegram_username: str | None = None,
    telegram_chat_id: str | None = None,
    monthly_budget: float | None = None,
) -> UserProfile | None:
    """Update editable account fields for a user. Email is intentionally immutable."""
    profile = session.get(UserProfile, user_id)
    if profile is None:
        return None

    profile.display_name = (
        display_name.strip() if display_name and display_name.strip() else None
    )
    profile.phone_number = (
        phone_number.strip() if phone_number and phone_number.strip() else None
    )
    profile.telegram_username = (
        telegram_username.strip().lstrip("@")
        if telegram_username and telegram_username.strip()
        else None
    )
    profile.telegram_chat_id = (
        telegram_chat_id.strip()
        if telegram_chat_id and telegram_chat_id.strip()
        else None
    )
    profile.monthly_budget = (
        float(monthly_budget)
        if monthly_budget is not None and monthly_budget > 0
        else None
    )
    session.flush()
    return profile


def list_user_alerts(session: Session, user_id: str) -> list[UserSearchAlert]:
    """Return all search alerts belonging to a user, newest first."""
    stmt = (
        select(UserSearchAlert)
        .where(UserSearchAlert.user_id == user_id)
        .order_by(UserSearchAlert.created_at.desc(), UserSearchAlert.id.desc())
    )
    return list(session.scalars(stmt).all())


def list_all_enabled_user_alerts(
    session: Session,
) -> list[tuple[UserSearchAlert, UserProfile]]:
    """Return all enabled user alerts paired with their owning UserProfile."""
    stmt = (
        select(UserSearchAlert, UserProfile)
        .join(UserProfile, UserSearchAlert.user_id == UserProfile.id)
        .where(UserSearchAlert.enabled.is_(True))
        .order_by(UserSearchAlert.id.asc())
    )
    return [(alert, profile) for alert, profile in session.execute(stmt).all()]


VALID_SAVED_LIST_TYPES = {"favorite", "watch_later"}


def toggle_saved_listing(
    session: Session,
    user_id: str,
    listing_id: int,
    list_type: str = "favorite",
    notes: str | None = None,
) -> bool:
    """Toggle a listing in a user's saved list ('favorite' or 'watch_later').

    Returns ``True`` if the listing is now saved, or ``False`` if it was removed.
    """
    if list_type not in VALID_SAVED_LIST_TYPES:
        raise ValueError(
            f"Invalid list_type '{list_type}'. Expected one of {sorted(VALID_SAVED_LIST_TYPES)}."
        )

    existing = session.scalar(
        select(UserSavedListing).where(
            UserSavedListing.user_id == user_id,
            UserSavedListing.listing_id == listing_id,
            UserSavedListing.list_type == list_type,
        )
    )
    if existing is not None:
        session.delete(existing)
        session.flush()
        return False

    saved = UserSavedListing(
        user_id=user_id,
        listing_id=listing_id,
        list_type=list_type,
        notes=notes.strip() if notes and notes.strip() else None,
    )
    session.add(saved)
    session.flush()
    return True


def update_saved_listing_note(
    session: Session,
    user_id: str,
    listing_id: int,
    list_type: str,
    notes: str | None,
) -> bool:
    """Update the personal note on a user's saved listing."""
    existing = session.scalar(
        select(UserSavedListing).where(
            UserSavedListing.user_id == user_id,
            UserSavedListing.listing_id == listing_id,
            UserSavedListing.list_type == list_type,
        )
    )
    if existing is None:
        return False
    existing.notes = notes.strip() if notes and notes.strip() else None
    session.flush()
    return True


def get_user_saved_map(session: Session, user_id: str) -> dict[int, dict[str, str | None]]:
    """Return ``{listing_id: {list_type: notes}}`` for all saved items of a user."""
    rows = session.scalars(
        select(UserSavedListing).where(UserSavedListing.user_id == user_id)
    ).all()
    result: dict[int, dict[str, str | None]] = {}
    for row in rows:
        result.setdefault(row.listing_id, {})[row.list_type] = row.notes
    return result


def list_user_saved_listings(
    session: Session,
    user_id: str,
    list_type: str | None = None,
) -> list[UserSavedListing]:
    """Return a user's saved listings (optionally filtered by list_type), newest first."""
    stmt = select(UserSavedListing).where(UserSavedListing.user_id == user_id)
    if list_type is not None:
        stmt = stmt.where(UserSavedListing.list_type == list_type)
    stmt = stmt.order_by(UserSavedListing.created_at.desc(), UserSavedListing.id.desc())
    return list(session.scalars(stmt).all())

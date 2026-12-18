"""SQLAlchemy 2.0 ORM models and Pydantic DTOs for MyRentMonitor."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from myrentmonitor.config import SearchProfile


def utcnow() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for all MyRentMonitor tables."""


class Listing(Base):
    """Normalized rental listing tracked across sources."""

    __tablename__ = "listings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    fingerprint: Mapped[str] = mapped_column(
        String(128), nullable=False, unique=True, index=True
    )
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    property_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="other", index=True
    )
    zone: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    municipality: Mapped[str] = mapped_column(
        String(128), nullable=False, default="Madrid", index=True
    )
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    size_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_per_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    rooms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bathrooms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    floor: Mapped[str | None] = mapped_column(String(64), nullable=True)
    has_elevator: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_furnished: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    image_urls_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_shared: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    max_roommates: Mapped[int | None] = mapped_column(Integer, nullable=True)
    has_private_bathroom: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    has_terrace: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    available_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, index=True
    )
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    price_history: Mapped[list[PriceHistory]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        order_by="PriceHistory.recorded_at",
    )
    transit_info: Mapped[TransitInfo | None] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        uselist=False,
    )
    ai_evaluation: Mapped[AIEvaluation | None] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        uselist=False,
    )
    sent_alerts: Mapped[list[SentAlert]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        order_by="SentAlert.sent_at",
    )
    source_offers: Mapped[list[ListingSourceOffer]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        order_by="ListingSourceOffer.price",
    )


class ListingSourceOffer(Base):
    """Per-platform publication & price tracked for a deduplicated canonical Listing."""

    __tablename__ = "listing_source_offers"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_listing_source_offer"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    price: Mapped[float] = mapped_column(Float, nullable=False)
    available_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, index=True
    )
    match_confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    match_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    listing: Mapped[Listing] = relationship(back_populates="source_offers")


class PriceHistory(Base):
    """Historical price snapshot for a listing."""

    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    price: Mapped[float] = mapped_column(Float, nullable=False)
    price_per_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    listing: Mapped[Listing] = relationship(back_populates="price_history")


class TransitInfo(Base):
    """Public transit accessibility evaluation for a listing."""

    __tablename__ = "transit_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    transit_score: Mapped[int] = mapped_column(Integer, nullable=False)
    nearest_metro_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nearest_metro_distance_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    nearest_metro_lines: Mapped[str | None] = mapped_column(String(255), nullable=True)
    nearest_cercanias_name: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    nearest_cercanias_distance_m: Mapped[float | None] = mapped_column(
        Float, nullable=True
    )
    bus_stops_within_300m: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    nearest_bus_distance_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="overpass")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    listing: Mapped[Listing] = relationship(back_populates="transit_info")


class TransitCache(Base):
    """Spatial grid cache for Overpass transit queries."""

    __tablename__ = "transit_cache"

    cell_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


class AIEvaluation(Base):
    """AI-generated opportunity evaluation for a listing."""

    __tablename__ = "ai_evaluations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    opportunity_score: Mapped[int] = mapped_column(Integer, nullable=False)
    is_seasonal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    utilities_included: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    agency_fee_mentioned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    price_vs_zone_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    pros: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    cons: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    model_used: Mapped[str] = mapped_column(String(128), nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    listing: Mapped[Listing] = relationship(back_populates="ai_evaluation")


class ZoneDailyStat(Base):
    """Daily aggregated rental market metrics by zone and property type."""

    __tablename__ = "zone_daily_stats"
    __table_args__ = (
        UniqueConstraint(
            "stat_date", "zone", "property_type", name="uq_zone_daily_stat"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    zone: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    property_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    listing_count: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_price: Mapped[float] = mapped_column(Float, nullable=False)
    median_price: Mapped[float] = mapped_column(Float, nullable=False)
    avg_price_per_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    median_price_per_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)


class UserProfile(Base):
    """Registered user profile (Supabase Auth UUID or local deterministic UUID)."""

    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True
    )
    display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    phone_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    telegram_username: Mapped[str | None] = mapped_column(String(80), nullable=True)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notification_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    monthly_budget: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    alerts: Mapped[list[UserSearchAlert]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        order_by="UserSearchAlert.created_at",
    )


def _safe_json_list(raw: str | None, default: list[str] | None = None) -> list[str]:
    if not raw:
        return list(default) if default is not None else []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    except (ValueError, TypeError):
        pass
    return list(default) if default is not None else []


class UserSearchAlert(Base):
    """Per-user saved search alert configuration."""

    __tablename__ = "user_search_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    zones_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    property_types_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    min_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_sqm: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_opportunity_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=65
    )
    min_transit_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exclude_seasonal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    living_arrangement: Mapped[str] = mapped_column(
        String(20), nullable=False, default="any"
    )
    max_roommates: Mapped[int | None] = mapped_column(Integer, nullable=True)
    private_bathroom_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    terrace_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    elevator_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    furnished_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    utilities_included_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    notify_on_price_drop_pct: Mapped[float] = mapped_column(
        Float, nullable=False, default=5.0
    )
    channels_json: Mapped[str] = mapped_column(
        Text, nullable=False, default='["telegram"]'
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    user: Mapped[UserProfile] = relationship(back_populates="alerts")

    def to_search_profile(self) -> SearchProfile:
        """Convert this database alert into a SearchProfile for matching/dispatch."""
        alert_id = f"user_alert_{self.id}" if self.id is not None else "user_alert_new"
        living = (
            self.living_arrangement
            if self.living_arrangement in ("any", "entire_place", "shared")
            else "any"
        )
        return SearchProfile(
            id=alert_id,
            name=self.name,
            enabled=self.enabled,
            zones=_safe_json_list(self.zones_json),
            property_types=_safe_json_list(self.property_types_json),  # type: ignore[arg-type]
            min_price=self.min_price,
            max_price=self.max_price,
            min_sqm=self.min_sqm,
            min_opportunity_score=self.min_opportunity_score,
            min_transit_score=self.min_transit_score,
            exclude_seasonal=self.exclude_seasonal,
            living_arrangement=living,  # type: ignore[arg-type]
            max_roommates=self.max_roommates,
            private_bathroom_only=self.private_bathroom_only,
            terrace_only=self.terrace_only,
            elevator_only=self.elevator_only,
            furnished_only=self.furnished_only,
            utilities_included_only=self.utilities_included_only,
            notify_on_price_drop_pct=self.notify_on_price_drop_pct,
            channels=[
                c
                for c in _safe_json_list(self.channels_json, default=["telegram"])
                if c == "telegram"
            ]
            or ["telegram"],
        )


class SentAlert(Base):
    """Audit log of notifications sent for listings and search profiles."""

    __tablename__ = "sent_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    search_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    listing: Mapped[Listing] = relationship(back_populates="sent_alerts")


class UserSavedListing(Base):
    """Per-user saved listings: favorites and watch-later bookmarks."""

    __tablename__ = "user_saved_listings"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "listing_id",
            "list_type",
            name="uq_user_saved_listing_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    list_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="favorite", index=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    user: Mapped[UserProfile] = relationship()
    listing: Mapped[Listing] = relationship()


# -----------------------------------------------------------------------------
# Pydantic DTOs (module boundaries)
# -----------------------------------------------------------------------------

PropertyTypeLiteral = Literal["room", "studio", "1br", "2br", "other"]
TransitSourceLiteral = Literal["overpass", "text_fallback", "cache"]


class RawListing(BaseModel):
    """Normalized listing payload produced by scrapers/collectors."""

    external_id: str
    source: str
    url: str
    title: str
    description: str = ""
    property_type: PropertyTypeLiteral = "other"
    zone: str
    municipality: str = "Madrid"
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    price: float = Field(gt=0)
    size_sqm: float | None = Field(default=None, gt=0)
    rooms: int | None = Field(default=None, ge=0)
    bathrooms: int | None = Field(default=None, ge=0)
    floor: str | None = None
    has_elevator: bool | None = None
    is_furnished: bool | None = None
    image_urls: list[str] = Field(default_factory=list)
    is_shared: bool | None = None
    max_roommates: int | None = Field(default=None, ge=0)
    has_private_bathroom: bool | None = None
    has_terrace: bool | None = None
    available_from: date | None = None
    fingerprint: str | None = None


class TransitAssessment(BaseModel):
    """Transit accessibility assessment returned by the transit scorer."""

    transit_score: int = Field(ge=0, le=100)
    nearest_metro_name: str | None = None
    nearest_metro_distance_m: float | None = Field(default=None, ge=0)
    nearest_metro_lines: str | None = None
    nearest_cercanias_name: str | None = None
    nearest_cercanias_distance_m: float | None = Field(default=None, ge=0)
    bus_stops_within_300m: int = Field(default=0, ge=0)
    nearest_bus_distance_m: float | None = Field(default=None, ge=0)
    summary: str = ""
    source: TransitSourceLiteral = "overpass"


class OpportunityEvaluation(BaseModel):
    """AI evaluation result returned by the opportunity evaluator."""

    opportunity_score: int = Field(ge=0, le=100)
    is_seasonal: bool = False
    utilities_included: bool | None = None
    agency_fee_mentioned: bool | None = None
    price_vs_zone_pct: float | None = None
    pros: list[str] = Field(default_factory=list)
    cons: list[str] = Field(default_factory=list)
    summary: str = ""
    model_used: str = ""


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"\s+", " ", value.strip().lower())


def compute_fingerprint(raw: RawListing) -> str:
    """Compute a deterministic cross-source deduplication fingerprint.

    Excludes price so price drops on the same listing resolve to the same record.
    """
    if raw.fingerprint:
        return raw.fingerprint

    size_bucket = str(round(raw.size_sqm)) if raw.size_sqm is not None else ""
    rooms_part = str(raw.rooms) if raw.rooms is not None else ""
    floor_part = _normalize_text(raw.floor)
    muni_part = _normalize_text(raw.municipality)
    zone_part = _normalize_text(raw.zone)
    type_part = _normalize_text(raw.property_type)

    addr_part = _normalize_text(raw.address)
    if addr_part:
        key = "|".join(
            ("addr", muni_part, zone_part, type_part, addr_part, size_bucket, rooms_part, floor_part)
        )
    elif raw.latitude is not None and raw.longitude is not None:
        key = "|".join(
            (
                "geo",
                muni_part,
                type_part,
                f"{raw.latitude:.4f}",
                f"{raw.longitude:.4f}",
                size_bucket,
                rooms_part,
                floor_part,
            )
        )
    else:
        key = "|".join(("ext", _normalize_text(raw.source), _normalize_text(raw.external_id)))

    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]

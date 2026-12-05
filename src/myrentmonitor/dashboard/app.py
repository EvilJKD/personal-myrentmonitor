"""MyRentMonitor Madrid — Interactive Streamlit & Plotly Dashboard."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import selectinload

from myrentmonitor.auth import AuthUser, SupabaseAuthClient
from myrentmonitor.config import (
    SearchesConfig,
    get_settings,
    load_searches,
)
from myrentmonitor.db import (
    get_or_create_user_profile,
    get_user_saved_map,
    init_db,
    list_user_alerts,
    normalize_database_url,
    session_scope,
    toggle_saved_listing,
    update_saved_listing_note,
    update_user_profile,
)
from myrentmonitor.models import Listing, UserProfile, UserSearchAlert, ZoneDailyStat

# -----------------------------------------------------------------------------
# Constants & Labels
# -----------------------------------------------------------------------------

SEARCHES_PATH = Path("config/searches.yaml")
LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo.svg"

PROPERTY_TYPE_LABELS: dict[str, str] = {
    "room": "Habitación",
    "studio": "Estudio",
    "1br": "1 habitación",
    "2br": "2 habitaciones",
    "other": "Otro",
}

LIVING_ARRANGEMENT_LABELS: dict[str, str] = {
    "any": "Todos",
    "entire_place": "Piso completo (solo)",
    "shared": "Piso compartido",
}

CHANNEL_LABELS: dict[str, str] = {
    "telegram": "Telegram",
    "email": "Email",
}

MADRID_DEFAULT_ZONES: list[str] = [
    "Centro",
    "Chamberí",
    "Retiro",
    "Salamanca",
    "Arganzuela",
    "Tetuán",
    "Chamartín",
    "Moncloa-Aravaca",
    "Latina",
    "Carabanchel",
    "Usera",
    "Puente de Vallecas",
    "Moratalaz",
    "Ciudad Lineal",
    "Hortaleza",
    "Villaverde",
    "Villa de Vallecas",
    "Vicálvaro",
    "San Blas-Canillejas",
    "Barajas",
    "Getafe",
    "Leganés",
    "Pozuelo de Alarcón",
    "Alcobendas",
    "Alcorcón",
    "Móstoles",
    "Fuenlabrada",
    "Las Rozas",
    "Majadahonda",
    "Tres Cantos",
    "San Sebastián de los Reyes",
]

DEFAULT_PROPERTY_TYPES: list[str] = ["room", "studio", "1br", "2br"]

MADRID_CENTER_LAT = 40.4168
MADRID_CENTER_LON = -3.7038

LISTING_COLUMNS: list[str] = [
    "id",
    "external_id",
    "source",
    "url",
    "title",
    "description",
    "property_type",
    "property_type_label",
    "zone",
    "municipality",
    "zone_label",
    "address",
    "latitude",
    "longitude",
    "price",
    "size_sqm",
    "price_per_sqm",
    "rooms",
    "bathrooms",
    "floor",
    "has_elevator",
    "is_furnished",
    "image_urls",
    "is_shared",
    "max_roommates",
    "has_private_bathroom",
    "has_terrace",
    "is_active",
    "first_seen_at",
    "last_seen_at",
    "opportunity_score",
    "is_seasonal",
    "utilities_included",
    "agency_fee_mentioned",
    "price_vs_zone_pct",
    "ai_pros",
    "ai_cons",
    "ai_summary",
    "ai_model_used",
    "transit_score",
    "nearest_metro_name",
    "nearest_metro_distance_m",
    "nearest_metro_lines",
    "nearest_cercanias_name",
    "nearest_cercanias_distance_m",
    "bus_stops_within_300m",
    "nearest_bus_distance_m",
    "transit_summary",
    "transit_source",
    "history_count",
    "original_price",
    "price_drop_amount",
    "price_drop_pct",
    "has_price_drop",
    "price_history_points",
]

ZONE_STAT_COLUMNS: list[str] = [
    "stat_date",
    "zone",
    "property_type",
    "property_type_label",
    "listing_count",
    "avg_price",
    "median_price",
    "avg_price_per_sqm",
    "median_price_per_sqm",
]


# -----------------------------------------------------------------------------
# Formatting & Parsing Helpers
# -----------------------------------------------------------------------------


def _parse_json_list(raw: str | None) -> list[str]:
    """Safely parse a JSON-encoded list of strings."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    except (json.JSONDecodeError, TypeError):
        pass
    return []


def _format_eur(value: float | int | None, decimals: int = 0) -> str:
    """Format a numeric value as Spanish Euro currency."""
    if value is None or pd.isna(value):
        return "N/D"
    formatted = f"{float(value):,.{decimals}f}"
    # Convert English separators (1,234.50) to Spanish (1.234,50)
    formatted = formatted.replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{formatted} €"


def _format_ppsqm(value: float | None) -> str:
    """Format price per square meter."""
    if value is None or pd.isna(value):
        return "N/D"
    formatted = f"{float(value):,.1f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{formatted} €/m²"


def _format_distance(meters: float | None) -> str:
    """Format distance in meters or kilometers."""
    if meters is None or pd.isna(meters):
        return "N/D"
    m = float(meters)
    if m >= 1000:
        return f"{m / 1000:.1f} km".replace(".", ",")
    return f"{int(round(m))} m"


def _format_pct(value: float | None, signed: bool = True) -> str:
    """Format a percentage in Spanish notation."""
    if value is None or pd.isna(value):
        return "N/D"
    val = float(value)
    sign = "+" if signed and val > 0 else ""
    return f"{sign}{val:.1f}%".replace(".", ",")


def _make_zone_label(zone: str, municipality: str) -> str:
    """Build a readable zone/municipality label."""
    z = (zone or "").strip()
    m = (municipality or "").strip()
    if not m or m.lower() == "madrid" or z.lower() == m.lower():
        return z or m or "Sin zona"
    return f"{z} ({m})"


def _get_db_backend_label() -> str:
    """Return a user-friendly label for the configured database engine."""
    raw_url = get_settings().database_url
    try:
        backend = make_url(normalize_database_url(raw_url)).get_backend_name()
    except Exception:
        return "Desconocida"
    if backend.startswith("postgresql"):
        return "PostgreSQL"
    if backend == "sqlite":
        return "SQLite"
    return backend.capitalize()


def _score_color(score: float | int | None) -> str:
    """Return a semantic color hex for a 0–100 score."""
    if score is None or pd.isna(score):
        return "#6b7280"
    val = float(score)
    if val >= 75:
        return "#16a34a"
    if val >= 50:
        return "#d97706"
    return "#dc2626"


def _escape(text: Any) -> str:
    """Escape arbitrary text for safe HTML rendering."""
    return html.escape("" if text is None else str(text))


@st.cache_data(show_spinner=False)
def _get_logo_data_uri() -> str:
    """Return the custom SVG logo encoded as a base64 data URI."""
    if not LOGO_PATH.exists():
        return ""
    svg_bytes = LOGO_PATH.read_bytes()
    b64 = base64.b64encode(svg_bytes).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


# -----------------------------------------------------------------------------
# Data Loading (SQLAlchemy -> DataFrames)
# -----------------------------------------------------------------------------


@st.cache_data(ttl=120, show_spinner=False)
def load_dashboard_data() -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """Initialize DB if needed and load listings + zone daily stats."""
    init_db()
    backend_label = _get_db_backend_label()

    listing_rows: list[dict[str, Any]] = []
    zone_stat_rows: list[dict[str, Any]] = []

    with session_scope() as session:
        listings = (
            session.scalars(
                select(Listing).options(
                    selectinload(Listing.transit_info),
                    selectinload(Listing.ai_evaluation),
                    selectinload(Listing.price_history),
                )
            )
            .unique()
            .all()
        )

        for item in listings:
            ai = item.ai_evaluation
            transit = item.transit_info
            history = sorted(
                item.price_history,
                key=lambda h: h.recorded_at,
            )

            original_price = history[0].price if history else item.price
            price_drop_amount = (
                round(original_price - item.price, 2)
                if len(history) >= 2 and item.price < original_price
                else 0.0
            )
            price_drop_pct = (
                round(((original_price - item.price) / original_price) * 100.0, 2)
                if len(history) >= 2 and original_price > 0 and item.price < original_price
                else 0.0
            )
            has_price_drop = len(history) >= 2 and item.price < original_price

            history_points = [
                {
                    "recorded_at": h.recorded_at,
                    "price": h.price,
                    "price_per_sqm": h.price_per_sqm,
                }
                for h in history
            ]

            listing_rows.append(
                {
                    "id": item.id,
                    "external_id": item.external_id,
                    "source": item.source,
                    "url": item.url,
                    "title": item.title,
                    "description": item.description,
                    "property_type": item.property_type,
                    "property_type_label": PROPERTY_TYPE_LABELS.get(
                        item.property_type, item.property_type
                    ),
                    "zone": item.zone,
                    "municipality": item.municipality,
                    "zone_label": _make_zone_label(item.zone, item.municipality),
                    "address": item.address,
                    "latitude": item.latitude,
                    "longitude": item.longitude,
                    "price": item.price,
                    "size_sqm": item.size_sqm,
                    "price_per_sqm": item.price_per_sqm,
                    "rooms": item.rooms,
                    "bathrooms": item.bathrooms,
                    "floor": item.floor,
                    "has_elevator": item.has_elevator,
                    "is_furnished": item.is_furnished,
                    "image_urls": _parse_json_list(item.image_urls_json),
                    "is_shared": item.is_shared,
                    "max_roommates": item.max_roommates,
                    "has_private_bathroom": item.has_private_bathroom,
                    "has_terrace": item.has_terrace,
                    "is_active": item.is_active,
                    "first_seen_at": item.first_seen_at,
                    "last_seen_at": item.last_seen_at,
                    "opportunity_score": ai.opportunity_score if ai else None,
                    "is_seasonal": ai.is_seasonal if ai else False,
                    "utilities_included": ai.utilities_included if ai else None,
                    "agency_fee_mentioned": ai.agency_fee_mentioned if ai else None,
                    "price_vs_zone_pct": ai.price_vs_zone_pct if ai else None,
                    "ai_pros": _parse_json_list(ai.pros) if ai else [],
                    "ai_cons": _parse_json_list(ai.cons) if ai else [],
                    "ai_summary": ai.summary if ai else "",
                    "ai_model_used": ai.model_used if ai else "",
                    "transit_score": transit.transit_score if transit else None,
                    "nearest_metro_name": transit.nearest_metro_name if transit else None,
                    "nearest_metro_distance_m": (
                        transit.nearest_metro_distance_m if transit else None
                    ),
                    "nearest_metro_lines": transit.nearest_metro_lines if transit else None,
                    "nearest_cercanias_name": (
                        transit.nearest_cercanias_name if transit else None
                    ),
                    "nearest_cercanias_distance_m": (
                        transit.nearest_cercanias_distance_m if transit else None
                    ),
                    "bus_stops_within_300m": (
                        transit.bus_stops_within_300m if transit else 0
                    ),
                    "nearest_bus_distance_m": (
                        transit.nearest_bus_distance_m if transit else None
                    ),
                    "transit_summary": transit.summary if transit else "",
                    "transit_source": transit.source if transit else "",
                    "history_count": len(history),
                    "original_price": original_price,
                    "price_drop_amount": price_drop_amount,
                    "price_drop_pct": price_drop_pct,
                    "has_price_drop": has_price_drop,
                    "price_history_points": history_points,
                }
            )

        stats = session.scalars(
            select(ZoneDailyStat).order_by(ZoneDailyStat.stat_date.asc())
        ).all()

        for stat in stats:
            zone_stat_rows.append(
                {
                    "stat_date": pd.to_datetime(stat.stat_date),
                    "zone": stat.zone,
                    "property_type": stat.property_type,
                    "property_type_label": PROPERTY_TYPE_LABELS.get(
                        stat.property_type, stat.property_type
                    ),
                    "listing_count": stat.listing_count,
                    "avg_price": stat.avg_price,
                    "median_price": stat.median_price,
                    "avg_price_per_sqm": stat.avg_price_per_sqm,
                    "median_price_per_sqm": stat.median_price_per_sqm,
                }
            )

    listings_df = (
        pd.DataFrame(listing_rows)
        if listing_rows
        else pd.DataFrame(columns=LISTING_COLUMNS)
    )
    zone_stats_df = (
        pd.DataFrame(zone_stat_rows)
        if zone_stat_rows
        else pd.DataFrame(columns=ZONE_STAT_COLUMNS)
    )

    return listings_df, zone_stats_df, backend_label


# -----------------------------------------------------------------------------
# Styling
# -----------------------------------------------------------------------------


def inject_custom_css() -> None:
    """Apply subtle, modern, light/dark-safe custom styling."""
    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.5rem;
            padding-bottom: 2.5rem;
        }
        .mrm-card {
            border: 1px solid rgba(128, 128, 128, 0.22);
            border-radius: 12px;
            padding: 1rem 1.2rem;
            margin-bottom: 0.9rem;
            background: rgba(128, 128, 128, 0.04);
            transition: border-color 0.15s ease;
        }
        .mrm-card:hover {
            border-color: rgba(59, 130, 246, 0.45);
        }
        .mrm-title {
            font-size: 1.08rem;
            font-weight: 700;
            margin-bottom: 0.2rem;
            line-height: 1.3;
        }
        .mrm-title a {
            text-decoration: none;
            color: inherit;
        }
        .mrm-title a:hover {
            text-decoration: underline;
            color: #2563eb;
        }
        .mrm-meta {
            font-size: 0.86rem;
            opacity: 0.8;
            margin-bottom: 0.55rem;
        }
        .mrm-badge {
            display: inline-block;
            padding: 0.18rem 0.55rem;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 600;
            margin-right: 0.35rem;
            margin-bottom: 0.3rem;
            border: 1px solid transparent;
        }
        .mrm-badge-green {
            background: rgba(22, 163, 74, 0.14);
            color: #15803d;
            border-color: rgba(22, 163, 74, 0.3);
        }
        .mrm-badge-amber {
            background: rgba(217, 119, 6, 0.15);
            color: #b45309;
            border-color: rgba(217, 119, 6, 0.32);
        }
        .mrm-badge-red {
            background: rgba(220, 38, 38, 0.14);
            color: #b91c1c;
            border-color: rgba(220, 38, 38, 0.3);
        }
        .mrm-badge-blue {
            background: rgba(37, 99, 235, 0.14);
            color: #1d4ed8;
            border-color: rgba(37, 99, 235, 0.3);
        }
        .mrm-badge-gray {
            background: rgba(107, 114, 128, 0.14);
            color: inherit;
            border-color: rgba(107, 114, 128, 0.28);
        }
        .mrm-badge-violet {
            background: rgba(99, 102, 241, 0.15);
            color: #4f46e5;
            border-color: rgba(99, 102, 241, 0.34);
        }
        .mrm-badge-teal {
            background: rgba(13, 148, 136, 0.14);
            color: #0f766e;
            border-color: rgba(13, 148, 136, 0.32);
        }
        .mrm-brand-header {
            display: flex;
            align-items: center;
            gap: 0.9rem;
            margin-bottom: 0.25rem;
        }
        .mrm-brand-title {
            font-size: 2.05rem;
            font-weight: 800;
            line-height: 1.15;
            letter-spacing: -0.02em;
            background: linear-gradient(135deg, #312e81 0%, #6366f1 52%, #f43f5e 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
            margin: 0;
        }
        .mrm-sidebar-brand {
            display: flex;
            align-items: center;
            gap: 0.65rem;
            margin-bottom: 0.5rem;
        }
        .mrm-sidebar-brand-title {
            font-size: 1.2rem;
            font-weight: 800;
            line-height: 1.15;
            background: linear-gradient(135deg, #4338ca 0%, #6366f1 55%, #f43f5e 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .mrm-user-box {
            padding: 0.65rem 0.8rem;
            border-radius: 10px;
            border: 1px solid rgba(99, 102, 241, 0.28);
            background: rgba(99, 102, 241, 0.06);
            font-size: 0.84rem;
            margin-bottom: 0.55rem;
        }
        .mrm-thumb-strip {
            display: flex;
            gap: 0.45rem;
            margin-top: 0.55rem;
            margin-bottom: 0.25rem;
            overflow-x: auto;
            padding-bottom: 0.15rem;
        }
        .mrm-thumb-link {
            position: relative;
            display: block;
            flex: 0 0 118px;
            height: 82px;
            border-radius: 9px;
            overflow: hidden;
            border: 1px solid rgba(128, 128, 128, 0.22);
            background: rgba(128, 128, 128, 0.08);
            text-decoration: none;
        }
        .mrm-thumb-link img {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
            transition: transform 0.2s ease;
        }
        .mrm-thumb-link:hover img {
            transform: scale(1.06);
        }
        .mrm-thumb-more {
            position: absolute;
            inset: 0;
            display: flex;
            align-items: center;
            justify-content: center;
            background: rgba(15, 23, 42, 0.58);
            color: #ffffff;
            font-size: 0.95rem;
            font-weight: 700;
            letter-spacing: 0.01em;
        }
        .mrm-lightbox-stage {
            width: 100%;
            min-height: 260px;
            max-height: 460px;
            display: flex;
            align-items: center;
            justify-content: center;
            background: rgba(15, 23, 42, 0.08);
            border: 1px solid rgba(128, 128, 128, 0.22);
            border-radius: 12px;
            overflow: hidden;
            margin-bottom: 0.65rem;
        }
        .mrm-lightbox-stage img {
            max-width: 100%;
            max-height: 455px;
            object-fit: contain;
            display: block;
            border-radius: 8px;
        }
        /* Pure CSS fullscreen carousel lightbox triggered by clicking any thumbnail */
        .mrm-lb-overlay {
            display: none;
            position: fixed;
            inset: 0;
            z-index: 999999;
            align-items: center;
            justify-content: center;
            padding: 1.25rem;
        }
        .mrm-lb-overlay:target {
            display: flex;
        }
        .mrm-lb-backdrop {
            position: fixed;
            inset: 0;
            background: rgba(15, 23, 42, 0.86);
            backdrop-filter: blur(6px);
            cursor: default;
            text-decoration: none;
        }
        .mrm-lb-dialog {
            position: relative;
            z-index: 1;
            max-width: 920px;
            width: 100%;
            background: #0f172a;
            color: #f8fafc;
            border-radius: 16px;
            border: 1px solid rgba(148, 163, 184, 0.25);
            box-shadow: 0 24px 64px rgba(0, 0, 0, 0.6);
            overflow: hidden;
            display: flex;
            flex-direction: column;
        }
        .mrm-lb-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 1rem;
            padding: 0.8rem 1.1rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.18);
            font-size: 0.92rem;
            font-weight: 600;
        }
        .mrm-lb-counter {
            font-size: 0.82rem;
            color: #cbd5e1;
            white-space: nowrap;
        }
        .mrm-lb-close {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 32px;
            height: 32px;
            border-radius: 999px;
            background: rgba(148, 163, 184, 0.18);
            color: #f8fafc !important;
            text-decoration: none !important;
            font-size: 1rem;
            font-weight: 700;
        }
        .mrm-lb-close:hover {
            background: rgba(244, 63, 94, 0.75);
        }
        .mrm-lb-body {
            position: relative;
            display: flex;
            align-items: center;
            justify-content: center;
            background: #020617;
            min-height: 340px;
            max-height: 70vh;
            padding: 0.75rem 3.5rem;
        }
        .mrm-lb-body img {
            max-width: 100%;
            max-height: 66vh;
            object-fit: contain;
            border-radius: 8px;
            display: block;
        }
        .mrm-lb-nav {
            position: absolute;
            top: 50%;
            transform: translateY(-50%);
            width: 44px;
            height: 44px;
            border-radius: 999px;
            background: rgba(15, 23, 42, 0.78);
            border: 1px solid rgba(148, 163, 184, 0.35);
            color: #ffffff !important;
            text-decoration: none !important;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.6rem;
            font-weight: 700;
            line-height: 1;
            transition: background 0.15s ease;
        }
        .mrm-lb-nav:hover {
            background: #6366f1;
        }
        .mrm-lb-prev {
            left: 0.85rem;
        }
        .mrm-lb-next {
            right: 0.85rem;
        }
        .mrm-lb-thumbs {
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 0.5rem;
            padding: 0.7rem 1rem;
            overflow-x: auto;
            background: #0f172a;
            border-top: 1px solid rgba(148, 163, 184, 0.18);
        }
        .mrm-lb-thumb {
            width: 64px;
            height: 44px;
            border-radius: 6px;
            overflow: hidden;
            border: 2px solid transparent;
            opacity: 0.65;
            flex-shrink: 0;
            display: block;
        }
        .mrm-lb-thumb.active, .mrm-lb-thumb:hover {
            border-color: #818cf8;
            opacity: 1;
        }
        .mrm-lb-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
        }
        .mrm-price {
            font-size: 1.35rem;
            font-weight: 800;
            line-height: 1.15;
        }
        .mrm-subprice {
            font-size: 0.84rem;
            opacity: 0.82;
            margin-top: 0.15rem;
        }
        .mrm-score-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
            padding: 0.25rem 0.65rem;
            border-radius: 8px;
            font-size: 0.84rem;
            font-weight: 700;
            margin-right: 0.4rem;
            margin-bottom: 0.3rem;
            color: #ffffff;
        }
        .mrm-transit-box {
            font-size: 0.85rem;
            padding: 0.6rem 0.85rem;
            border-radius: 8px;
            background: rgba(37, 99, 235, 0.06);
            border: 1px solid rgba(37, 99, 235, 0.16);
            margin-top: 0.45rem;
            margin-bottom: 0.65rem;
        }
        .mrm-ai-box {
            font-size: 0.87rem;
            padding: 0.75rem 0.95rem;
            border-radius: 8px;
            background: rgba(128, 128, 128, 0.06);
            border-left: 3px solid #2563eb;
            margin-top: 0.4rem;
            margin-bottom: 0.95rem;
        }
        .mrm-status-box {
            padding: 0.75rem 0.9rem;
            border-radius: 10px;
            border: 1px solid rgba(128, 128, 128, 0.24);
            background: rgba(128, 128, 128, 0.05);
            font-size: 0.86rem;
            margin-bottom: 0.8rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


# -----------------------------------------------------------------------------
# Auth & User Session Helpers
# -----------------------------------------------------------------------------


def _get_current_user() -> AuthUser | None:
    """Return the signed-in AuthUser from Streamlit session state, if any."""
    user = st.session_state.get("auth_user")
    return user if isinstance(user, AuthUser) else None


def _sync_and_store_user(
    user: AuthUser,
    *,
    phone_number: str | None = None,
    telegram_username: str | None = None,
    telegram_chat_id: str | None = None,
    notification_email: str | None = None,
    monthly_budget: float | None = None,
) -> None:
    """Ensure the authenticated user exists in `user_profiles` and store in session."""
    with session_scope() as session:
        profile = get_or_create_user_profile(
            session,
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            phone_number=phone_number,
            telegram_username=telegram_username,
            telegram_chat_id=telegram_chat_id,
            notification_email=notification_email,
            monthly_budget=monthly_budget,
        )
        if profile.display_name and not user.display_name:
            user = user.model_copy(update={"display_name": profile.display_name})
    st.session_state["auth_user"] = user


def _load_user_profile(auth_user: AuthUser | None) -> UserProfile | None:
    """Fetch the full UserProfile row for the signed-in user."""
    if auth_user is None:
        return None
    try:
        with session_scope() as session:
            profile = get_or_create_user_profile(
                session,
                user_id=auth_user.id,
                email=auth_user.email,
                display_name=auth_user.display_name,
            )
            session.expunge(profile)
            return profile
    except Exception:
        return None


def render_auth_gate() -> None:
    """Render a minimalist, centered mandatory Login / Register screen."""
    settings = get_settings()
    is_supabase = SupabaseAuthClient.is_supabase_configured(settings)
    logo_uri = _get_logo_data_uri()

    st.markdown("<div style='height: 2.2rem;'></div>", unsafe_allow_html=True)
    _, center_col, _ = st.columns([1.15, 1.7, 1.15])

    with center_col:
        if logo_uri:
            st.markdown(
                f"""
                <div style="text-align:center; margin-bottom:1.25rem;">
                    <img src="{logo_uri}" width="64" height="64" alt="MyRentMonitor Madrid" style="margin-bottom:0.5rem;" />
                    <h1 class="mrm-brand-title" style="font-size:1.95rem; text-align:center;">MyRentMonitor Madrid</h1>
                    <p style="opacity:0.76; font-size:0.93rem; margin-top:0.25rem;">
                        Inicia sesión o crea tu cuenta para acceder a oportunidades, alertas y guardados.
                    </p>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            st.markdown("### 🏠 MyRentMonitor Madrid")
            st.caption("Inicia sesión o crea tu cuenta para continuar.")

        with st.container(border=True):
            tab_in, tab_up = st.tabs(["Iniciar sesión", "Crear cuenta"])

            with tab_in:
                with st.form("auth_gate_signin_form"):
                    email_in = st.text_input(
                        "Correo electrónico",
                        placeholder="tu@email.com",
                        key="gate_in_email",
                    )
                    pass_in = (
                        st.text_input(
                            "Contraseña",
                            type="password",
                            key="gate_in_pass",
                        )
                        if is_supabase
                        else ""
                    )
                    submitted_in = st.form_submit_button(
                        "Entrar",
                        type="primary",
                        use_container_width=True,
                    )

                if submitted_in:
                    if not email_in.strip() or "@" not in email_in:
                        st.error("Introduce un correo electrónico válido.")
                    elif is_supabase:
                        if not pass_in:
                            st.error("Introduce tu contraseña.")
                        else:
                            auth_user, err = SupabaseAuthClient.sign_in(
                                email_in, pass_in, settings
                            )
                            if err or auth_user is None:
                                st.error(err or "No se pudo iniciar sesión.")
                            else:
                                _sync_and_store_user(auth_user)
                                st.rerun()
                    else:
                        auth_user = SupabaseAuthClient.local_sign_in(email_in, None)
                        _sync_and_store_user(auth_user)
                        st.rerun()

            with tab_up:
                with st.form("auth_gate_signup_form"):
                    reg_name = st.text_input(
                        "Nombre",
                        placeholder="Tu nombre",
                        key="gate_up_name",
                    )
                    reg_email = st.text_input(
                        "Correo electrónico *",
                        placeholder="tu@email.com",
                        help="Se usará para acceder y recibir alertas. No podrá cambiarse más adelante.",
                        key="gate_up_email",
                    )
                    reg_pass = (
                        st.text_input(
                            "Contraseña *",
                            type="password",
                            help="Mínimo 6 caracteres.",
                            key="gate_up_pass",
                        )
                        if is_supabase
                        else ""
                    )

                    col_p, col_tg = st.columns(2)
                    with col_p:
                        reg_phone = st.text_input(
                            "Número de teléfono / Telegram",
                            placeholder="+34 600 123 456",
                            key="gate_up_phone",
                        )
                    with col_tg:
                        reg_tg_user = st.text_input(
                            "Usuario de Telegram",
                            placeholder="@tu_usuario",
                            key="gate_up_tg_user",
                        )

                    col_cid, col_bud = st.columns(2)
                    with col_cid:
                        reg_tg_chat = st.text_input(
                            "Telegram Chat ID (opcional)",
                            placeholder="Ej: 123456789",
                            help="Puedes obtenerlo escribiendo a @userinfobot en Telegram.",
                            key="gate_up_tg_chat",
                        )
                    with col_bud:
                        reg_budget = st.number_input(
                            "Presupuesto mensual (€/mes)",
                            min_value=0,
                            max_value=10000,
                            value=900,
                            step=50,
                            help="0 = sin presupuesto fijado. Se usa para destacar oportunidades acordes a tu presupuesto.",
                            key="gate_up_budget",
                        )

                    submitted_up = st.form_submit_button(
                        "Crear cuenta",
                        type="primary",
                        use_container_width=True,
                    )

                if submitted_up:
                    if not reg_email.strip() or "@" not in reg_email:
                        st.error("Introduce un correo electrónico válido.")
                    elif is_supabase and len(reg_pass) < 6:
                        st.error("La contraseña debe tener al menos 6 caracteres.")
                    else:
                        budget_val = float(reg_budget) if reg_budget > 0 else None
                        if is_supabase:
                            auth_user, err = SupabaseAuthClient.sign_up(
                                reg_email, reg_pass, reg_name or None, settings
                            )
                            if err or auth_user is None:
                                st.error(err or "No se pudo crear la cuenta.")
                            else:
                                _sync_and_store_user(
                                    auth_user,
                                    phone_number=reg_phone or None,
                                    telegram_username=reg_tg_user or None,
                                    telegram_chat_id=reg_tg_chat or None,
                                    notification_email=reg_email,
                                    monthly_budget=budget_val,
                                )
                                if not auth_user.access_token:
                                    st.info(
                                        "Cuenta creada. Revisa tu correo si Supabase requiere confirmación."
                                    )
                                st.rerun()
                        else:
                            auth_user = SupabaseAuthClient.local_sign_in(
                                reg_email, reg_name or None
                            )
                            _sync_and_store_user(
                                auth_user,
                                phone_number=reg_phone or None,
                                telegram_username=reg_tg_user or None,
                                telegram_chat_id=reg_tg_chat or None,
                                notification_email=reg_email,
                                monthly_budget=budget_val,
                            )
                            st.rerun()

            if not is_supabase:
                st.divider()
                if st.button(
                    "⚡ Entrar con cuenta Demo",
                    use_container_width=True,
                    key="gate_demo_btn",
                ):
                    demo_user = SupabaseAuthClient.local_sign_in(
                        "demo@myrentmonitor.local", "Usuario Demo"
                    )
                    _sync_and_store_user(demo_user, monthly_budget=900.0)
                    st.rerun()


# -----------------------------------------------------------------------------
# Sidebar & Filtering
# -----------------------------------------------------------------------------


def render_sidebar(
    listings_df: pd.DataFrame,
    backend_label: str,
    user_profile: UserProfile | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Render sidebar status + global filters and return filtered DataFrame."""
    user_budget = (
        float(user_profile.monthly_budget)
        if user_profile is not None and user_profile.monthly_budget
        else None
    )

    with st.sidebar:
        logo_uri = _get_logo_data_uri()
        if logo_uri:
            st.markdown(
                f"""
                <div class="mrm-sidebar-brand">
                    <img src="{logo_uri}" width="38" height="38" alt="MyRentMonitor"/>
                    <div>
                        <div class="mrm-sidebar-brand-title">MyRentMonitor</div>
                        <div style="font-size:0.76rem; opacity:0.75;">Madrid y alrededores</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            st.markdown("## 🏠 MyRentMonitor")
            st.caption("Monitor de alquileres · Madrid y alrededores")

        total_count = len(listings_df)
        active_count = (
            int(listings_df["is_active"].sum()) if total_count > 0 else 0
        )

        st.markdown(
            f"""
            <div class="mrm-status-box">
                <strong>🗄️ Base de datos:</strong> {_escape(backend_label)}<br/>
                <strong>📊 Anuncios rastreados:</strong> {total_count:,}<br/>
                <strong>🟢 Activos:</strong> {active_count:,}
            </div>
            """.replace(",", "."),
            unsafe_allow_html=True,
        )

        if st.button("🔄 Actualizar datos", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

        st.divider()
        st.markdown("### 🎛️ Filtros globales")

        # 1. Zona / Municipio
        zone_options = (
            sorted(listings_df["zone_label"].dropna().unique().tolist())
            if total_count > 0
            else []
        )
        selected_zone_labels = st.multiselect(
            "Zona / Municipio",
            options=zone_options,
            default=[],
            placeholder="Todas las zonas",
        )

        # 2. Tipo de vivienda
        existing_types = (
            listings_df["property_type"].dropna().unique().tolist()
            if total_count > 0
            else []
        )
        type_options = list(DEFAULT_PROPERTY_TYPES)
        for t in existing_types:
            if t not in type_options:
                type_options.append(t)

        selected_types = st.multiselect(
            "Tipo de vivienda",
            options=type_options,
            default=[],
            format_func=lambda t: PROPERTY_TYPE_LABELS.get(t, t),
            placeholder="Todos los tipos",
        )

        # 3. Modalidad / Convivencia
        living_arrangement = st.radio(
            "Modalidad / Convivencia",
            options=["Todos", "Piso completo (solo)", "Piso compartido"],
            index=0,
            key="sidebar_living_arrangement",
        )

        # 4. Máx. compañeros de piso
        max_roommates_choice = st.selectbox(
            "Máx. compañeros de piso",
            options=["Sin límite", "1", "2", "3", "4+"],
            index=0,
            key="sidebar_max_roommates",
            help="Filtra pisos compartidos según el número máximo de compañeros.",
        )

        # 5. Rango de precio (€)
        if total_count > 0:
            raw_min = int(listings_df["price"].min())
            raw_max = int(listings_df["price"].max())
            slider_min = max(0, (raw_min // 50) * 50)
            slider_max = ((raw_max // 50) + 1) * 50
            if slider_max <= slider_min:
                slider_max = slider_min + 100
        else:
            slider_min, slider_max = 0, 3000

        price_range = st.slider(
            "Rango de precio (€/mes)",
            min_value=slider_min,
            max_value=slider_max,
            value=(slider_min, slider_max),
            step=25,
        )

        # 6. Características
        st.markdown("**Características**")
        only_private_bath = st.checkbox("🚿 Baño privado", value=False, key="filter_private_bath")
        only_terrace = st.checkbox("🌿 Con terraza / balcón", value=False, key="filter_terrace")
        only_elevator = st.checkbox("🛗 Con ascensor", value=False, key="filter_elevator")
        only_furnished = st.checkbox("🛋️ Amueblado", value=False, key="filter_furnished")
        only_utilities = st.checkbox("💡 Gastos incluidos", value=False, key="filter_utilities")

        # 7. Score IA mínimo
        min_ai_score = st.slider(
            "Score IA mínimo",
            min_value=0,
            max_value=100,
            value=0,
            step=5,
            help="Si es 0, también se muestran anuncios pendientes de evaluación IA.",
        )

        # 8. Score Conectividad mínimo
        min_transit_score = st.slider(
            "Score Conectividad mínimo",
            min_value=0,
            max_value=100,
            value=0,
            step=5,
            help="Si es 0, también se muestran anuncios sin datos de transporte.",
        )

        # 9. Ocultar alquiler temporal & solo activos
        hide_seasonal = st.checkbox("Ocultar alquiler temporal", value=False)
        only_active = st.checkbox("Solo anuncios activos", value=True)

        st.divider()
        only_within_budget = False
        if user_budget is not None:
            only_within_budget = st.toggle(
                f"💸 Solo dentro de mi presupuesto (≤ {int(round(user_budget))} €)",
                value=False,
                key="sidebar_only_budget",
                help="Usa el presupuesto configurado en tu pestaña Mi Cuenta.",
            )

        show_gemini_analysis = st.toggle(
            "🤖 Mostrar Análisis Gemini en tarjetas",
            value=True,
            key="sidebar_show_gemini",
            help="Activa o desactiva el bloque de resumen, pros y contras de Gemini en cada tarjeta.",
        )

    # Apply filters safely
    filtered = listings_df.copy()
    if len(filtered) > 0:
        if only_active:
            filtered = filtered[filtered["is_active"] == True]  # noqa: E712

        if selected_zone_labels:
            filtered = filtered[filtered["zone_label"].isin(selected_zone_labels)]

        if selected_types:
            filtered = filtered[filtered["property_type"].isin(selected_types)]

        if living_arrangement == "Piso completo (solo)":
            filtered = filtered[
                (filtered["is_shared"] == False)  # noqa: E712
                | (filtered["is_shared"].isna() & (filtered["property_type"] != "room"))
            ]
        elif living_arrangement == "Piso compartido":
            filtered = filtered[
                (filtered["is_shared"] == True)  # noqa: E712
                | (filtered["is_shared"].isna() & (filtered["property_type"] == "room"))
            ]

        if max_roommates_choice != "Sin límite":
            if max_roommates_choice == "4+":
                filtered = filtered[
                    filtered["max_roommates"].notna() & (filtered["max_roommates"] >= 4)
                ]
            else:
                roommate_limit = int(max_roommates_choice)
                filtered = filtered[
                    (
                        filtered["max_roommates"].notna()
                        & (filtered["max_roommates"] <= roommate_limit)
                    )
                    | (filtered["is_shared"] == False)  # noqa: E712
                ]

        filtered = filtered[
            (filtered["price"] >= price_range[0])
            & (filtered["price"] <= price_range[1])
        ]

        if only_private_bath:
            filtered = filtered[filtered["has_private_bathroom"] == True]  # noqa: E712

        if only_terrace:
            filtered = filtered[filtered["has_terrace"] == True]  # noqa: E712

        if only_elevator:
            filtered = filtered[filtered["has_elevator"] == True]  # noqa: E712

        if only_furnished:
            filtered = filtered[filtered["is_furnished"] == True]  # noqa: E712

        if only_utilities:
            filtered = filtered[filtered["utilities_included"] == True]  # noqa: E712

        if min_ai_score > 0:
            filtered = filtered[
                filtered["opportunity_score"].notna()
                & (filtered["opportunity_score"] >= min_ai_score)
            ]

        if min_transit_score > 0:
            filtered = filtered[
                filtered["transit_score"].notna()
                & (filtered["transit_score"] >= min_transit_score)
            ]

        if hide_seasonal:
            filtered = filtered[filtered["is_seasonal"] != True]  # noqa: E712

        if only_within_budget and user_budget is not None:
            filtered = filtered[filtered["price"] <= user_budget]

    # Map selected zone labels back to raw zone names for ZoneDailyStat filtering
    selected_raw_zones: list[str] = []
    if selected_zone_labels and len(listings_df) > 0:
        selected_raw_zones = (
            listings_df.loc[
                listings_df["zone_label"].isin(selected_zone_labels), "zone"
            ]
            .dropna()
            .unique()
            .tolist()
        )

    filters_meta = {
        "selected_zone_labels": selected_zone_labels,
        "selected_raw_zones": selected_raw_zones,
        "selected_types": selected_types,
        "living_arrangement": living_arrangement,
        "max_roommates": max_roommates_choice,
        "only_private_bath": only_private_bath,
        "only_terrace": only_terrace,
        "only_elevator": only_elevator,
        "only_furnished": only_furnished,
        "only_utilities": only_utilities,
        "price_range": price_range,
        "min_ai_score": min_ai_score,
        "min_transit_score": min_transit_score,
        "hide_seasonal": hide_seasonal,
        "only_active": only_active,
        "only_within_budget": only_within_budget,
        "show_gemini_analysis": show_gemini_analysis,
    }
    return filtered, filters_meta


# -----------------------------------------------------------------------------
# Tab 1: 🔥 Oportunidades
# -----------------------------------------------------------------------------


def _build_transit_line(row: pd.Series) -> str:
    """Format nearest Metro, Cercanías and Bus details into a concise HTML snippet."""
    parts: list[str] = []

    metro_name = row.get("nearest_metro_name")
    metro_dist = row.get("nearest_metro_distance_m")
    metro_lines = row.get("nearest_metro_lines")
    if metro_name:
        lines_txt = f" ({_escape(metro_lines)})" if metro_lines else ""
        parts.append(
            f"🚇 <strong>Metro:</strong> {_escape(metro_name)}{lines_txt} · {_format_distance(metro_dist)}"
        )

    cerc_name = row.get("nearest_cercanias_name")
    cerc_dist = row.get("nearest_cercanias_distance_m")
    if cerc_name:
        parts.append(
            f"🚆 <strong>Cercanías:</strong> {_escape(cerc_name)} · {_format_distance(cerc_dist)}"
        )

    bus_count = row.get("bus_stops_within_300m")
    bus_dist = row.get("nearest_bus_distance_m")
    if bus_count and int(bus_count) > 0:
        dist_txt = f" (más cercana a {_format_distance(bus_dist)})" if pd.notna(bus_dist) else ""
        parts.append(f"🚌 <strong>Bus (&lt;300m):</strong> {int(bus_count)} paradas{dist_txt}")
    elif pd.notna(bus_dist):
        parts.append(f"🚌 <strong>Bus más cercano:</strong> {_format_distance(bus_dist)}")

    if not parts:
        summary = row.get("transit_summary")
        if summary:
            return f"🧭 {_escape(summary)}"
        return "🧭 Sin datos de transporte público disponibles."

    return " &nbsp;|&nbsp; ".join(parts)


@st.dialog("🖼️ Galería de fotos", width="large")
def _open_photo_gallery() -> None:
    """Native Streamlit lightbox viewer for external listing photos."""
    modal = st.session_state.get("_gallery_modal")
    if not isinstance(modal, dict):
        st.info("No hay imágenes seleccionadas.")
        return

    urls: list[str] = [u for u in (modal.get("urls") or []) if isinstance(u, str) and u.strip()]
    if not urls:
        st.info("Este anuncio no tiene fotos disponibles.")
        return

    total = len(urls)
    idx = int(modal.get("index", 0)) % total
    modal["index"] = idx
    current_url = urls[idx]

    st.markdown(f"**{modal.get('title', 'Anuncio')}**")
    zone_txt = modal.get("zone_label") or ""
    if zone_txt:
        st.caption(f"📍 {zone_txt}")

    escaped_img = _escape(current_url)
    st.markdown(
        f"""
        <div class="mrm-lightbox-stage">
            <img src="{escaped_img}" alt="Foto {idx + 1} de {total}"
                 onerror="this.onerror=null; this.outerHTML='<div style=&quot;padding:2rem;opacity:0.7;text-align:center;&quot;>⚠️ No se pudo cargar la imagen externa.<br/><small>Prueba a abrirla en una pestaña nueva.</small></div>';" />
        </div>
        """,
        unsafe_allow_html=True,
    )

    nav_prev, nav_counter, nav_next = st.columns([1.2, 1.4, 1.2])
    with nav_prev:
        if st.button("◀ Anterior", use_container_width=True, disabled=(total <= 1), key="gallery_prev_btn"):
            modal["index"] = (idx - 1) % total
            st.rerun(scope="fragment")
    with nav_counter:
        st.markdown(
            f"<div style='text-align:center; padding-top:0.42rem; font-weight:700;'>"
            f"{idx + 1} / {total}</div>",
            unsafe_allow_html=True,
        )
    with nav_next:
        if st.button("Siguiente ▶", use_container_width=True, disabled=(total <= 1), key="gallery_next_btn"):
            modal["index"] = (idx + 1) % total
            st.rerun(scope="fragment")

    # Quick thumbnail / photo selector when there are multiple photos
    if total > 1:
        max_selectors = min(total, 8)
        sel_cols = st.columns(max_selectors)
        for i in range(max_selectors):
            with sel_cols[i]:
                is_active = i == idx
                if st.button(
                    f"📷 {i + 1}",
                    key=f"gallery_jump_{i}",
                    type="primary" if is_active else "secondary",
                    use_container_width=True,
                ):
                    modal["index"] = i
                    st.rerun(scope="fragment")

    st.divider()
    link_c1, link_c2 = st.columns(2)
    with link_c1:
        st.link_button("🔗 Abrir imagen original", current_url, use_container_width=True)
    with link_c2:
        listing_url = modal.get("listing_url") or current_url
        st.link_button("🏠 Abrir anuncio", listing_url, use_container_width=True)


def _build_thumbnail_strip_html(
    image_urls: list[str], title: str, listing_id: int
) -> str:
    """Build a compact horizontal thumbnail strip + inline CSS carousel lightbox."""
    if not image_urls:
        return ""

    visible = image_urls[:4]
    total = len(image_urls)
    extra_count = total - len(visible)
    safe_title = _escape(title)
    thumbs: list[str] = []

    for i, img_url in enumerate(visible):
        safe_url = _escape(img_url)
        safe_alt = _escape(f"{title} - foto {i + 1}")
        overlay = (
            f'<div class="mrm-thumb-more">+{extra_count}</div>'
            if i == len(visible) - 1 and extra_count > 0
            else ""
        )
        thumbs.append(
            f'<a class="mrm-thumb-link" href="#mrm-lb-{listing_id}-{i}" '
            f'title="Abrir carrusel en foto {i + 1} de {total}">'
            f'<img src="{safe_url}" alt="{safe_alt}" loading="lazy" '
            f'onerror="this.onerror=null; this.closest(\'.mrm-thumb-link\').style.display=\'none\';" />'
            f"{overlay}</a>"
        )

    # Fullscreen carousel slides (pure CSS :target, zero page reload, no new tab)
    slides: list[str] = []
    for i, img_url in enumerate(image_urls):
        safe_url = _escape(img_url)
        prev_i = (i - 1) % total
        next_i = (i + 1) % total
        nav_html = ""
        if total > 1:
            nav_html = (
                f'<a href="#mrm-lb-{listing_id}-{prev_i}" class="mrm-lb-nav mrm-lb-prev" aria-label="Foto anterior">‹</a>'
                f'<a href="#mrm-lb-{listing_id}-{next_i}" class="mrm-lb-nav mrm-lb-next" aria-label="Foto siguiente">›</a>'
            )

        lb_thumbs_html = ""
        if total > 1:
            lb_thumb_items = "".join(
                f'<a href="#mrm-lb-{listing_id}-{j}" class="mrm-lb-thumb {"active" if j == i else ""}">'
                f'<img src="{_escape(u)}" alt="Miniatura {j + 1}" loading="lazy" /></a>'
                for j, u in enumerate(image_urls)
            )
            lb_thumbs_html = f'<div class="mrm-lb-thumbs">{lb_thumb_items}</div>'

        slides.append(
            f'<div id="mrm-lb-{listing_id}-{i}" class="mrm-lb-overlay">'
            f'<a href="#mrm-lb-close" class="mrm-lb-backdrop" aria-label="Cerrar carrusel"></a>'
            f'<div class="mrm-lb-dialog">'
            f'<div class="mrm-lb-header">'
            f'<span>{safe_title}</span>'
            f'<div style="display:flex; align-items:center; gap:0.75rem;">'
            f'<span class="mrm-lb-counter">Foto {i + 1} / {total}</span>'
            f'<a href="#mrm-lb-close" class="mrm-lb-close" title="Cerrar">✕</a>'
            f'</div>'
            f'</div>'
            f'<div class="mrm-lb-body">'
            f'{nav_html}'
            f'<img src="{safe_url}" alt="{safe_title} - foto {i + 1}" />'
            f'</div>'
            f'{lb_thumbs_html}'
            f'</div>'
            f'</div>'
        )

    return f'<div class="mrm-thumb-strip">{"".join(thumbs)}</div>{"".join(slides)}'


def _load_user_saved_map(
    auth_user: AuthUser | None,
) -> dict[int, dict[str, str | None]]:
    """Fetch {listing_id: {list_type: notes}} for the signed-in user."""
    if auth_user is None:
        return {}
    try:
        with session_scope() as session:
            return get_user_saved_map(session, auth_user.id)
    except Exception:
        return {}


def _render_opportunity_card(
    row: pd.Series,
    auth_user: AuthUser | None = None,
    saved_map: dict[int, dict[str, str | None]] | None = None,
    key_prefix: str = "opps",
    show_gemini: bool = True,
    monthly_budget: float | None = None,
) -> None:
    """Render a rich card for a single listing with photo strip and lightbox gallery."""
    title = _escape(row["title"])
    url = _escape(row["url"])
    zone_label = _escape(row["zone_label"])
    prop_label = _escape(row["property_type_label"])
    source = _escape(row["source"])

    # Physical details
    details: list[str] = [f"📍 {zone_label}", f"🏠 {prop_label}"]
    if pd.notna(row["size_sqm"]):
        details.append(f"📐 {int(round(float(row['size_sqm'])))} m²")
    if pd.notna(row["rooms"]):
        details.append(f"🛏️ {int(row['rooms'])} hab.")
    if pd.notna(row["bathrooms"]):
        details.append(f"🚿 {int(row['bathrooms'])} baño(s)")
    if row["floor"]:
        details.append(f"🏢 Planta {_escape(row['floor'])}")
    if row["has_elevator"] is True:
        details.append("🛗 Ascensor")
    if row["is_furnished"] is True:
        details.append("🛋️ Amueblado")
    details.append(f"🌐 {source}")

    # Scores
    ai_score = row["opportunity_score"]
    transit_score = row["transit_score"]
    ai_score_txt = f"{int(ai_score)}/100" if pd.notna(ai_score) else "N/D"
    transit_score_txt = f"{int(transit_score)}/100" if pd.notna(transit_score) else "N/D"
    ai_color = _score_color(ai_score)
    transit_color = _score_color(transit_score)

    # Price & vs zone
    price_txt = _format_eur(row["price"])
    ppsqm_txt = _format_ppsqm(row["price_per_sqm"])
    vs_zone = row["price_vs_zone_pct"]
    vs_zone_html = ""
    if pd.notna(vs_zone):
        vs_val = float(vs_zone)
        vs_cls = "mrm-badge-green" if vs_val <= 0 else "mrm-badge-red"
        vs_zone_html = (
            f'<span class="mrm-badge {vs_cls}">'
            f'{_format_pct(vs_val, signed=True)} vs media zona</span>'
        )

    # Badges
    badges: list[str] = []
    if monthly_budget is not None and monthly_budget > 0 and pd.notna(row["price"]):
        diff = float(row["price"]) - float(monthly_budget)
        if diff <= 0:
            saved_amt = int(round(abs(diff)))
            txt = (
                f"💸 En tu presupuesto (-{saved_amt} €)"
                if saved_amt > 0
                else "💸 Justo en tu presupuesto"
            )
            badges.append(f'<span class="mrm-badge mrm-badge-green">{txt}</span>')
        else:
            over_amt = int(round(diff))
            badges.append(
                f'<span class="mrm-badge mrm-badge-red">💸 +{over_amt} € sobre presupuesto</span>'
            )
    if row["source"] == "mock_madrid":
        badges.append('<span class="mrm-badge mrm-badge-amber">🧪 DEMO (simulado)</span>')

    is_shared = row.get("is_shared")
    max_rm = row.get("max_roommates")
    if is_shared is True or (pd.isna(is_shared) and row["property_type"] == "room"):
        if pd.notna(max_rm) and int(max_rm) > 0:
            badges.append(
                f'<span class="mrm-badge mrm-badge-violet">👥 Compartido (máx. {int(max_rm)} comp.)</span>'
            )
        else:
            badges.append('<span class="mrm-badge mrm-badge-violet">👥 Piso compartido</span>')
    elif is_shared is False:
        badges.append('<span class="mrm-badge mrm-badge-teal">🏠 Piso completo</span>')

    if row.get("has_private_bathroom") is True:
        badges.append('<span class="mrm-badge mrm-badge-blue">🚿 Baño privado</span>')

    if row.get("has_terrace") is True:
        badges.append('<span class="mrm-badge mrm-badge-green">🌿 Terraza/Balcón</span>')

    if row["has_price_drop"]:
        badges.append(
            f'<span class="mrm-badge mrm-badge-green">'
            f'📉 Bajada -{_format_pct(row["price_drop_pct"], signed=False)} '
            f'(antes {_format_eur(row["original_price"])})</span>'
        )
    if row["is_seasonal"] is True:
        badges.append('<span class="mrm-badge mrm-badge-amber">⏳ Alquiler Temporal</span>')
    elif pd.notna(ai_score):
        badges.append('<span class="mrm-badge mrm-badge-blue">✅ Larga Estancia</span>')

    if row["utilities_included"] is True:
        badges.append('<span class="mrm-badge mrm-badge-green">💡 Gastos incluidos</span>')
    elif row["utilities_included"] is False:
        badges.append('<span class="mrm-badge mrm-badge-gray">💡 Gastos aparte</span>')

    if row["agency_fee_mentioned"] is True:
        badges.append('<span class="mrm-badge mrm-badge-red">⚠️ Posible comisión agencia</span>')

    raw_images = row.get("image_urls")
    image_urls = (
        [u for u in raw_images if isinstance(u, str) and u.strip()]
        if isinstance(raw_images, list)
        else []
    )
    thumb_strip_html = _build_thumbnail_strip_html(
        image_urls, str(row["title"]), int(row["id"])
    )

    transit_html = _build_transit_line(row)

    # Gemini AI summary, pros, cons
    ai_summary = (row.get("ai_summary") or "").strip()
    pros: list[str] = row.get("ai_pros") or []
    cons: list[str] = row.get("ai_cons") or []

    ai_block_html = ""
    if show_gemini and (ai_summary or pros or cons):
        pros_html = "".join(
            f"<li>✅ {_escape(p)}</li>" for p in pros
        )
        cons_html = "".join(
            f"<li>⚠️ {_escape(c)}</li>" for c in cons
        )
        lists_html = ""
        if pros_html or cons_html:
            lists_html = (
                '<div style="display:flex; gap:1.5rem; flex-wrap:wrap; margin-top:0.4rem;">'
                + (
                    f'<div style="flex:1; min-width:220px;"><strong>Pros</strong>'
                    f'<ul style="margin:0.2rem 0 0 1.1rem; padding:0;">{pros_html}</ul></div>'
                    if pros_html
                    else ""
                )
                + (
                    f'<div style="flex:1; min-width:220px;"><strong>Contras</strong>'
                    f'<ul style="margin:0.2rem 0 0 1.1rem; padding:0;">{cons_html}</ul></div>'
                    if cons_html
                    else ""
                )
                + "</div>"
            )
        summary_html = f"<div>🤖 <strong>Análisis Gemini:</strong> {_escape(ai_summary)}</div>" if ai_summary else ""
        ai_block_html = f'<div class="mrm-ai-box">{summary_html}{lists_html}</div>'

    listing_id = int(row["id"])
    saved_lists = (saved_map or {}).get(listing_id, {})
    is_favorite = "favorite" in saved_lists
    is_watch_later = "watch_later" in saved_lists

    with st.container(border=True):
        top_left, top_right = st.columns([5.0, 1.25], vertical_alignment="top")

        with top_left:
            st.markdown(
                f"""
                <div class="mrm-title">
                    <a href="{url}" target="_blank" rel="noopener noreferrer">{title} ↗</a>
                </div>
                <div class="mrm-meta">{" · ".join(details)}</div>
                <div>
                    <span class="mrm-score-pill" style="background:{ai_color};">✨ Score IA: {ai_score_txt}</span>
                    <span class="mrm-score-pill" style="background:{transit_color};">🚇 Conectividad: {transit_score_txt}</span>
                    {vs_zone_html}
                    {"".join(badges)}
                </div>
                {thumb_strip_html}
                """,
                unsafe_allow_html=True,
            )

        with top_right:
            st.markdown(
                f"""
                <div style="text-align:right; margin-bottom:0.65rem;">
                    <div class="mrm-price">{price_txt}<span style="font-size:0.8rem; font-weight:500;">/mes</span></div>
                    <div class="mrm-subprice">{ppsqm_txt}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            if st.button(
                "⭐ Favorito" if is_favorite else "☆ Favorito",
                key=f"{key_prefix}_fav_{listing_id}",
                type="primary" if is_favorite else "secondary",
                use_container_width=True,
                help="Quitar de favoritos" if is_favorite else "Añadir a favoritos",
            ):
                if auth_user is None:
                    st.toast(
                        "Inicia sesión en la barra lateral para guardar favoritos en tu cuenta.",
                        icon="🔒",
                    )
                else:
                    with session_scope() as session:
                        get_or_create_user_profile(
                            session,
                            user_id=auth_user.id,
                            email=auth_user.email,
                            display_name=auth_user.display_name,
                        )
                        added = toggle_saved_listing(
                            session, auth_user.id, listing_id, "favorite"
                        )
                    st.toast(
                        "Añadido a tus favoritos." if added else "Eliminado de favoritos.",
                        icon="⭐" if added else "🗑️",
                    )
                    st.rerun()

            if st.button(
                "📌 Guardado" if is_watch_later else "🔖 Más tarde",
                key=f"{key_prefix}_later_{listing_id}",
                type="primary" if is_watch_later else "secondary",
                use_container_width=True,
                help="Quitar de ver más tarde" if is_watch_later else "Guardar para ver más tarde",
            ):
                if auth_user is None:
                    st.toast(
                        "Inicia sesión en la barra lateral para guardar anuncios para más tarde.",
                        icon="🔒",
                    )
                else:
                    with session_scope() as session:
                        get_or_create_user_profile(
                            session,
                            user_id=auth_user.id,
                            email=auth_user.email,
                            display_name=auth_user.display_name,
                        )
                        added = toggle_saved_listing(
                            session, auth_user.id, listing_id, "watch_later"
                        )
                    st.toast(
                        "Guardado para ver más tarde." if added else "Quitado de ver más tarde.",
                        icon="🔖" if added else "🗑️",
                    )
                    st.rerun()

        st.markdown(
            f"""
            <div class="mrm-transit-box">{transit_html}</div>
            {ai_block_html}
            """,
            unsafe_allow_html=True,
        )


def render_tab_opportunities(
    df: pd.DataFrame,
    auth_user: AuthUser | None = None,
    saved_map: dict[int, dict[str, str | None]] | None = None,
    show_gemini: bool = True,
    monthly_budget: float | None = None,
) -> None:
    """Render Tab 1: KPI cards and ranked list of top opportunities."""
    if df.empty:
        st.info("No hay anuncios que coincidan con los filtros seleccionados.")
        return

    # KPI metrics
    active_count = int(df["is_active"].sum())
    avg_price = df["price"].mean()
    valid_ppsqm = df["price_per_sqm"].dropna()
    avg_ppsqm = valid_ppsqm.mean() if not valid_ppsqm.empty else None
    top_opps = int((df["opportunity_score"].fillna(-1) >= 70).sum())
    recent_drops = int(df["has_price_drop"].sum())

    if monthly_budget is not None and monthly_budget > 0:
        in_budget = int((df["price"] <= monthly_budget).sum())
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Anuncios activos", f"{active_count:,}".replace(",", "."))
        c2.metric("Precio medio", _format_eur(avg_price))
        c3.metric(
            f"En presupuesto (≤{int(round(monthly_budget))} €)",
            f"{in_budget:,}".replace(",", "."),
        )
        c4.metric("Mejores oportunidades (≥70)", f"{top_opps:,}".replace(",", "."))
        c5.metric("Bajadas recientes", f"{recent_drops:,}".replace(",", "."))
    else:
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Anuncios activos", f"{active_count:,}".replace(",", "."))
        c2.metric("Precio medio", _format_eur(avg_price))
        c3.metric("€/m² medio", _format_ppsqm(avg_ppsqm))
        c4.metric("Mejores oportunidades (≥70)", f"{top_opps:,}".replace(",", "."))
        c5.metric("Bajadas recientes", f"{recent_drops:,}".replace(",", "."))

    st.divider()

    # Controls
    ctrl1, ctrl2, ctrl3 = st.columns([2, 1.4, 1])
    with ctrl1:
        sort_option = st.selectbox(
            "Ordenar por",
            options=[
                "Score IA (mayor a menor)",
                "Precio (menor a mayor)",
                "€/m² (menor a mayor)",
                "Conectividad (mayor a menor)",
                "Bajada de precio (%)",
                "Más recientes",
            ],
            index=0,
        )
    with ctrl2:
        view_mode = st.radio(
            "Vista",
            options=["Tarjetas detalladas", "Tabla compacta"],
            horizontal=True,
        )
    with ctrl3:
        page_options = [n for n in (15, 30, 50, 100) if n < len(df)]
        page_options.append(len(df))
        max_items = st.selectbox(
            "Mostrar",
            options=page_options,
            format_func=lambda n: f"Todos ({n})" if n == len(df) else f"Top {n}",
            index=0,
        )

    sorted_df = df.copy()
    if sort_option == "Score IA (mayor a menor)":
        sorted_df = sorted_df.sort_values(
            by=["opportunity_score", "transit_score", "price"],
            ascending=[False, False, True],
            na_position="last",
        )
    elif sort_option == "Precio (menor a mayor)":
        sorted_df = sorted_df.sort_values(
            by=["price", "opportunity_score"], ascending=[True, False], na_position="last"
        )
    elif sort_option == "€/m² (menor a mayor)":
        sorted_df = sorted_df.sort_values(
            by=["price_per_sqm", "price"], ascending=[True, True], na_position="last"
        )
    elif sort_option == "Conectividad (mayor a menor)":
        sorted_df = sorted_df.sort_values(
            by=["transit_score", "opportunity_score"],
            ascending=[False, False],
            na_position="last",
        )
    elif sort_option == "Bajada de precio (%)":
        sorted_df = sorted_df.sort_values(
            by=["price_drop_pct", "opportunity_score"],
            ascending=[False, False],
            na_position="last",
        )
    else:
        sorted_df = sorted_df.sort_values(
            by=["first_seen_at", "id"], ascending=[False, False], na_position="last"
        )

    display_df = sorted_df.head(int(max_items))
    st.caption(
        f"Mostrando **{len(display_df)}** de **{len(sorted_df)}** anuncios filtrados."
    )

    if view_mode == "Tabla compacta":
        table_df = pd.DataFrame(
            {
                "Título": display_df["title"],
                "Zona": display_df["zone_label"],
                "Tipo": display_df["property_type_label"],
                "Precio (€)": display_df["price"],
                "€/m²": display_df["price_per_sqm"],
                "vs Zona (%)": display_df["price_vs_zone_pct"],
                "Score IA": display_df["opportunity_score"],
                "Conectividad": display_df["transit_score"],
                "Metro cercano": display_df["nearest_metro_name"].fillna("—"),
                "Temporal": display_df["is_seasonal"].map({True: "Sí", False: "No"}),
                "Gastos incl.": display_df["utilities_included"].map(
                    {True: "Sí", False: "No"}
                ).fillna("N/D"),
                "Enlace": display_df["url"],
            }
        )
        st.dataframe(
            table_df,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Precio (€)": st.column_config.NumberColumn(format="%d €"),
                "€/m²": st.column_config.NumberColumn(format="%.1f €"),
                "vs Zona (%)": st.column_config.NumberColumn(format="%+.1f%%"),
                "Score IA": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Conectividad": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Enlace": st.column_config.LinkColumn("Enlace", display_text="Abrir ↗"),
            },
        )
    else:
        for _, row in display_df.iterrows():
            _render_opportunity_card(
                row,
                auth_user=auth_user,
                saved_map=saved_map,
                key_prefix="opps",
                show_gemini=show_gemini,
                monthly_budget=monthly_budget,
            )


# -----------------------------------------------------------------------------
# Tab 1b: ⭐ Guardados (Favoritos & Ver más tarde por usuario)
# -----------------------------------------------------------------------------


def render_tab_saved(
    listings_df: pd.DataFrame,
    auth_user: AuthUser | None,
    saved_map: dict[int, dict[str, str | None]],
    show_gemini: bool = True,
    monthly_budget: float | None = None,
) -> None:
    """Render the per-user Favorites and Watch Later tab with personal notes."""
    st.subheader("⭐ Mis publicaciones guardadas")

    if auth_user is None:
        st.info(
            "🔒 **Inicia sesión en la barra lateral** para guardar tus pisos favoritos, "
            "marcar anuncios para ver más tarde y añadir notas personales vinculadas a tu cuenta."
        )
        return

    fav_ids = {lid for lid, lists in saved_map.items() if "favorite" in lists}
    later_ids = {lid for lid, lists in saved_map.items() if "watch_later" in lists}
    all_saved_ids = fav_ids | later_ids

    k1, k2, k3 = st.columns(3)
    k1.metric("Total guardados", len(all_saved_ids))
    k2.metric("⭐ Favoritos", len(fav_ids))
    k3.metric("🔖 Ver más tarde", len(later_ids))

    if not all_saved_ids or listings_df.empty:
        st.info(
            "Todavía no tienes publicaciones guardadas. Ve a la pestaña **🔥 Oportunidades** "
            "y pulsa **☆ Favorito** o **🔖 Ver más tarde** en cualquier anuncio."
        )
        return

    filter_mode = st.radio(
        "Mostrar lista",
        options=["Todos", "⭐ Favoritos", "🔖 Ver más tarde"],
        horizontal=True,
        key="saved_tab_filter",
    )

    if filter_mode == "⭐ Favoritos":
        target_ids = fav_ids
        note_list_type = "favorite"
    elif filter_mode == "🔖 Ver más tarde":
        target_ids = later_ids
        note_list_type = "watch_later"
    else:
        target_ids = all_saved_ids
        note_list_type = None

    saved_df = listings_df[listings_df["id"].isin(target_ids)].copy()
    if saved_df.empty:
        st.info("No hay anuncios en esta lista.")
        return

    saved_df = saved_df.sort_values(
        by=["opportunity_score", "price"], ascending=[False, True], na_position="last"
    )

    for _, row in saved_df.iterrows():
        lid = int(row["id"])
        _render_opportunity_card(
            row,
            auth_user=auth_user,
            saved_map=saved_map,
            key_prefix="saved",
            show_gemini=show_gemini,
            monthly_budget=monthly_budget,
        )

        # Personal note editor for this saved listing
        entry_lists = saved_map.get(lid, {})
        active_list_type = (
            note_list_type
            if (note_list_type and note_list_type in entry_lists)
            else ("favorite" if "favorite" in entry_lists else "watch_later")
        )
        current_note = entry_lists.get(active_list_type) or ""

        note_col, save_col = st.columns([4.5, 1.2])
        with note_col:
            new_note = st.text_input(
                "Nota personal",
                value=current_note,
                placeholder="Ej: Llamar el lunes, muy cerca del metro, preguntar por calefacción...",
                key=f"saved_note_input_{lid}",
                label_visibility="collapsed",
            )
        with save_col:
            if st.button(
                "💾 Guardar nota",
                key=f"saved_note_btn_{lid}",
                use_container_width=True,
            ):
                with session_scope() as session:
                    update_saved_listing_note(
                        session, auth_user.id, lid, active_list_type, new_note
                    )
                st.toast("Nota guardada.", icon="💾")
                st.rerun()
        st.markdown("<div style='margin-bottom:0.5rem;'></div>", unsafe_allow_html=True)


# -----------------------------------------------------------------------------
# Tab 2: 📈 Tendencias por Zona
# -----------------------------------------------------------------------------


def _aggregate_zone_daily_stats(stats_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate ZoneDailyStat by (stat_date, zone) weighted by listing_count."""
    if stats_df.empty:
        return pd.DataFrame(
            columns=[
                "stat_date",
                "zone",
                "avg_price",
                "median_price",
                "avg_price_per_sqm",
                "median_price_per_sqm",
                "listing_count",
            ]
        )

    records: list[dict[str, Any]] = []
    for (stat_date, zone), grp in stats_df.groupby(["stat_date", "zone"], sort=True):
        weights = grp["listing_count"].clip(lower=1)
        total_n = int(grp["listing_count"].sum())

        avg_price = float((grp["avg_price"] * weights).sum() / weights.sum())
        median_price = float((grp["median_price"] * weights).sum() / weights.sum())

        valid_avg_sqm = grp.dropna(subset=["avg_price_per_sqm"])
        if not valid_avg_sqm.empty:
            w_sqm = valid_avg_sqm["listing_count"].clip(lower=1)
            avg_ppsqm = float(
                (valid_avg_sqm["avg_price_per_sqm"] * w_sqm).sum() / w_sqm.sum()
            )
        else:
            avg_ppsqm = None

        valid_med_sqm = grp.dropna(subset=["median_price_per_sqm"])
        if not valid_med_sqm.empty:
            w_msqm = valid_med_sqm["listing_count"].clip(lower=1)
            median_ppsqm = float(
                (valid_med_sqm["median_price_per_sqm"] * w_msqm).sum() / w_msqm.sum()
            )
        else:
            median_ppsqm = None

        records.append(
            {
                "stat_date": stat_date,
                "zone": zone,
                "avg_price": round(avg_price, 2),
                "median_price": round(median_price, 2),
                "avg_price_per_sqm": round(avg_ppsqm, 2) if avg_ppsqm is not None else None,
                "median_price_per_sqm": (
                    round(median_ppsqm, 2) if median_ppsqm is not None else None
                ),
                "listing_count": total_n,
            }
        )

    return pd.DataFrame(records).sort_values(["stat_date", "zone"])


def render_tab_trends(
    df: pd.DataFrame,
    zone_stats_df: pd.DataFrame,
    filters_meta: dict[str, Any],
) -> None:
    """Render Tab 2: Historical evolution, zone comparison bars, and distribution plots."""
    st.subheader("Evolución temporal por zona")

    stats_filtered = zone_stats_df.copy()
    if not stats_filtered.empty:
        selected_raw_zones = filters_meta.get("selected_raw_zones") or []
        selected_types = filters_meta.get("selected_types") or []
        if selected_raw_zones:
            stats_filtered = stats_filtered[
                stats_filtered["zone"].isin(selected_raw_zones)
            ]
        if selected_types:
            stats_filtered = stats_filtered[
                stats_filtered["property_type"].isin(selected_types)
            ]

    if stats_filtered.empty:
        st.info(
            "Todavía no hay estadísticas históricas (`zone_daily_stats`) para los filtros seleccionados."
        )
    else:
        stat_mode = st.radio(
            "Estadístico de evolución",
            options=["Mediana", "Media"],
            horizontal=True,
            key="trends_stat_mode",
        )
        agg_stats = _aggregate_zone_daily_stats(stats_filtered)
        price_col = "median_price" if stat_mode == "Mediana" else "avg_price"
        ppsqm_col = (
            "median_price_per_sqm" if stat_mode == "Mediana" else "avg_price_per_sqm"
        )

        col_left, col_right = st.columns(2)
        with col_left:
            fig_price = px.line(
                agg_stats,
                x="stat_date",
                y=price_col,
                color="zone",
                markers=True,
                title=f"Evolución del precio ({stat_mode.lower()}, €/mes)",
                labels={
                    "stat_date": "Fecha",
                    price_col: "Precio (€/mes)",
                    "zone": "Zona",
                },
                hover_data={"listing_count": True},
            )
            fig_price.update_layout(
                hovermode="x unified",
                legend_title_text="Zona",
                margin=dict(l=10, r=10, t=45, b=10),
            )
            st.plotly_chart(fig_price, use_container_width=True)

        with col_right:
            ppsqm_plot_df = agg_stats.dropna(subset=[ppsqm_col])
            if ppsqm_plot_df.empty:
                st.info("No hay datos históricos de €/m² para las zonas seleccionadas.")
            else:
                fig_ppsqm = px.line(
                    ppsqm_plot_df,
                    x="stat_date",
                    y=ppsqm_col,
                    color="zone",
                    markers=True,
                    title=f"Evolución del precio por m² ({stat_mode.lower()}, €/m²)",
                    labels={
                        "stat_date": "Fecha",
                        ppsqm_col: "Precio (€/m²)",
                        "zone": "Zona",
                    },
                    hover_data={"listing_count": True},
                )
                fig_ppsqm.update_layout(
                    hovermode="x unified",
                    legend_title_text="Zona",
                    margin=dict(l=10, r=10, t=45, b=10),
                )
                st.plotly_chart(fig_ppsqm, use_container_width=True)

    st.divider()
    st.subheader("Comparativa actual entre barrios de Madrid y municipios")

    if df.empty:
        st.info("No hay anuncios filtrados para comparar zonas.")
        return

    zone_comp = (
        df.groupby("zone_label", as_index=False)
        .agg(
            median_price=("price", "median"),
            median_ppsqm=("price_per_sqm", "median"),
            count=("id", "count"),
        )
        .sort_values("median_price", ascending=False)
    )

    bar_col1, bar_col2 = st.columns(2)
    with bar_col1:
        fig_bar_price = px.bar(
            zone_comp,
            x="zone_label",
            y="median_price",
            color="median_price",
            color_continuous_scale="Blues",
            text_auto=".0f",
            title="Precio mediano mensual por zona (€)",
            labels={
                "zone_label": "Zona / Municipio",
                "median_price": "Precio mediano (€)",
                "count": "Anuncios",
            },
            hover_data={"count": True, "median_price": ":.0f"},
        )
        fig_bar_price.update_layout(
            coloraxis_showscale=False,
            xaxis_tickangle=-30,
            margin=dict(l=10, r=10, t=45, b=10),
        )
        st.plotly_chart(fig_bar_price, use_container_width=True)

    with bar_col2:
        zone_comp_sqm = zone_comp.dropna(subset=["median_ppsqm"]).sort_values(
            "median_ppsqm", ascending=False
        )
        if zone_comp_sqm.empty:
            st.info("No hay suficientes datos de superficie (m²) para calcular €/m² por zona.")
        else:
            fig_bar_sqm = px.bar(
                zone_comp_sqm,
                x="zone_label",
                y="median_ppsqm",
                color="median_ppsqm",
                color_continuous_scale="Teal",
                text_auto=".1f",
                title="Precio mediano por m² según zona (€/m²)",
                labels={
                    "zone_label": "Zona / Municipio",
                    "median_ppsqm": "Mediana €/m²",
                    "count": "Anuncios",
                },
                hover_data={"count": True, "median_ppsqm": ":.1f"},
            )
            fig_bar_sqm.update_layout(
                coloraxis_showscale=False,
                xaxis_tickangle=-30,
                margin=dict(l=10, r=10, t=45, b=10),
            )
            st.plotly_chart(fig_bar_sqm, use_container_width=True)

    st.divider()
    st.subheader("Distribución de precios por tipo de vivienda")

    dist_chart_type = st.radio(
        "Tipo de gráfico",
        options=["Violín (con caja)", "Diagrama de caja (Box)"],
        horizontal=True,
        key="dist_chart_type",
    )

    if dist_chart_type == "Violín (con caja)":
        fig_dist = px.violin(
            df,
            x="property_type_label",
            y="price",
            color="property_type_label",
            box=True,
            points="outliers",
            title="Distribución de precios mensuales por tipología",
            labels={
                "property_type_label": "Tipo de vivienda",
                "price": "Precio (€/mes)",
            },
            hover_data=["title", "zone_label", "size_sqm"],
        )
    else:
        fig_dist = px.box(
            df,
            x="property_type_label",
            y="price",
            color="property_type_label",
            points="outliers",
            title="Distribución de precios mensuales por tipología",
            labels={
                "property_type_label": "Tipo de vivienda",
                "price": "Precio (€/mes)",
            },
            hover_data=["title", "zone_label", "size_sqm"],
        )

    fig_dist.update_layout(
        showlegend=False,
        margin=dict(l=10, r=10, t=45, b=10),
    )
    st.plotly_chart(fig_dist, use_container_width=True)


# -----------------------------------------------------------------------------
# Tab 3: 🚇 Mapa y Conectividad
# -----------------------------------------------------------------------------


def render_tab_map_and_transit(df: pd.DataFrame) -> None:
    """Render Tab 3: Interactive OpenStreetMap scatter_mapbox and Price vs Transit scatter."""
    if df.empty:
        st.info("No hay anuncios filtrados para mostrar en el mapa.")
        return

    st.subheader("Mapa de anuncios en Madrid y alrededores")

    geo_df = df.dropna(subset=["latitude", "longitude"]).copy()
    if geo_df.empty:
        st.info(
            "Ninguno de los anuncios filtrados tiene coordenadas geográficas (`latitude`, `longitude`)."
        )
    else:
        color_choice = st.radio(
            "Colorear mapa por",
            options=["Score IA", "Precio (€)", "Score Conectividad", "€/m²"],
            horizontal=True,
            key="map_color_choice",
        )

        color_map = {
            "Score IA": ("opportunity_score", "RdYlGn", "Score IA"),
            "Precio (€)": ("price", "Turbo", "Precio (€)"),
            "Score Conectividad": ("transit_score", "Viridis", "Conectividad"),
            "€/m²": ("price_per_sqm", "YlOrRd", "€/m²"),
        }
        color_col, color_scale, color_label = color_map[color_choice]

        # Prepare friendly hover columns
        geo_df["metro_hover"] = geo_df.apply(
            lambda r: (
                f"{r['nearest_metro_name']} ({_format_distance(r['nearest_metro_distance_m'])})"
                if pd.notna(r["nearest_metro_name"]) and r["nearest_metro_name"]
                else "N/D"
            ),
            axis=1,
        )
        geo_df["cercanias_hover"] = geo_df.apply(
            lambda r: (
                f"{r['nearest_cercanias_name']} ({_format_distance(r['nearest_cercanias_distance_m'])})"
                if pd.notna(r["nearest_cercanias_name"]) and r["nearest_cercanias_name"]
                else "N/D"
            ),
            axis=1,
        )
        geo_df["ppsqm_hover"] = geo_df["price_per_sqm"].apply(_format_ppsqm)
        geo_df["price_hover"] = geo_df["price"].apply(_format_eur)
        geo_df["ai_hover"] = geo_df["opportunity_score"].apply(
            lambda v: f"{int(v)}/100" if pd.notna(v) else "N/D"
        )
        geo_df["transit_hover"] = geo_df["transit_score"].apply(
            lambda v: f"{int(v)}/100" if pd.notna(v) else "N/D"
        )

        # Fallback if chosen color column is all NaN
        plot_color_col = color_col if geo_df[color_col].notna().any() else "price"
        if plot_color_col != color_col:
            color_scale = "Turbo"
            color_label = "Precio (€)"

        center_lat = float(geo_df["latitude"].mean())
        center_lon = float(geo_df["longitude"].mean())

        fig_map = px.scatter_map(
            geo_df,
            lat="latitude",
            lon="longitude",
            color=plot_color_col,
            color_continuous_scale=color_scale,
            hover_name="title",
            custom_data=[
                "zone_label",
                "property_type_label",
                "price_hover",
                "ppsqm_hover",
                "ai_hover",
                "transit_hover",
                "metro_hover",
                "cercanias_hover",
                "bus_stops_within_300m",
            ],
            zoom=11,
            center={"lat": center_lat or MADRID_CENTER_LAT, "lon": center_lon or MADRID_CENTER_LON},
            map_style="open-street-map",
            height=540,
            labels={plot_color_col: color_label},
        )
        fig_map.update_traces(
            marker=dict(size=12, opacity=0.88),
            hovertemplate=(
                "<b>%{hovertext}</b><br>"
                "Zona: %{customdata[0]} · %{customdata[1]}<br>"
                "Precio: <b>%{customdata[2]}</b> (%{customdata[3]})<br>"
                "Score IA: <b>%{customdata[4]}</b> · Conectividad: <b>%{customdata[5]}</b><br>"
                "🚇 Metro: %{customdata[6]}<br>"
                "🚆 Cercanías: %{customdata[7]}<br>"
                "🚌 Paradas bus (&lt;300m): %{customdata[8]}"
                "<extra></extra>"
            ),
        )
        fig_map.update_layout(margin=dict(l=0, r=0, t=10, b=0))
        st.plotly_chart(fig_map, use_container_width=True)

    st.divider()
    st.subheader("Relación Precio vs. Conectividad (detectar chollos bien comunicados)")

    transit_df = df.dropna(subset=["transit_score"]).copy()
    if transit_df.empty:
        st.info(
            "Ninguno de los anuncios filtrados tiene puntuación de conectividad (`transit_score`)."
        )
        return

    scatter_color = (
        "opportunity_score"
        if transit_df["opportunity_score"].notna().any()
        else "zone_label"
    )
    scatter_kwargs: dict[str, Any] = {
        "x": "transit_score",
        "y": "price",
        "color": scatter_color,
        "hover_name": "title",
        "hover_data": {
            "zone_label": True,
            "property_type_label": True,
            "price": ":.0f",
            "price_per_sqm": ":.1f",
            "transit_score": True,
            "opportunity_score": True,
            "nearest_metro_name": True,
        },
        "labels": {
            "transit_score": "Score Conectividad (0–100)",
            "price": "Precio (€/mes)",
            "opportunity_score": "Score IA",
            "zone_label": "Zona",
            "property_type_label": "Tipo",
            "price_per_sqm": "€/m²",
            "nearest_metro_name": "Metro más cercano",
        },
        "title": "Precio mensual vs. Score de Conectividad",
    }
    if scatter_color == "opportunity_score":
        scatter_kwargs["color_continuous_scale"] = "RdYlGn"

    fig_scatter = px.scatter(transit_df, **scatter_kwargs)
    fig_scatter.update_traces(marker=dict(size=11, opacity=0.85, line=dict(width=0.6, color="white")))

    med_transit = float(transit_df["transit_score"].median())
    med_price = float(transit_df["price"].median())
    fig_scatter.add_vline(
        x=med_transit, line_dash="dot", line_color="rgba(128,128,128,0.6)"
    )
    fig_scatter.add_hline(
        y=med_price, line_dash="dot", line_color="rgba(128,128,128,0.6)"
    )
    fig_scatter.add_annotation(
        x=min(98, max(med_transit + 12, float(transit_df["transit_score"].max()) - 5)),
        y=float(transit_df["price"].min()),
        text="🎯 Zona chollo: menor precio + alta conectividad",
        showarrow=False,
        font=dict(size=12, color="#16a34a"),
        bgcolor="rgba(22, 163, 74, 0.10)",
        bordercolor="rgba(22, 163, 74, 0.35)",
        borderpad=4,
    )
    fig_scatter.update_layout(margin=dict(l=10, r=10, t=45, b=10))
    st.plotly_chart(fig_scatter, use_container_width=True)


# -----------------------------------------------------------------------------
# Tab 4: 📉 Historial de Bajadas
# -----------------------------------------------------------------------------


def render_tab_price_drops(df: pd.DataFrame) -> None:
    """Render Tab 4: Properties with price drops and selectable price history chart."""
    if df.empty:
        st.info("No hay anuncios filtrados para analizar el historial de precios.")
        return

    dropped_df = (
        df[df["has_price_drop"] == True]  # noqa: E712
        .sort_values(by=["price_drop_pct", "price_drop_amount"], ascending=[False, False])
        .copy()
    )

    if dropped_df.empty:
        st.info(
            "No se han detectado bajadas de precio en los anuncios filtrados. "
            "Cuando un anuncio registre cambios a la baja en `price_history`, aparecerá aquí."
        )
    else:
        c1, c2, c3 = st.columns(3)
        c1.metric("Anuncios con bajada", f"{len(dropped_df):,}".replace(",", "."))
        c2.metric("Bajada media", _format_pct(-dropped_df["price_drop_pct"].mean(), signed=True))
        top_drop_row = dropped_df.iloc[0]
        c3.metric(
            "Mayor bajada",
            _format_pct(-float(top_drop_row["price_drop_pct"]), signed=True),
            delta=f"-{_format_eur(top_drop_row['price_drop_amount'])}",
            delta_color="normal",
        )

        st.subheader("Listado de anuncios rebajados")
        drops_table = pd.DataFrame(
            {
                "Título": dropped_df["title"],
                "Zona": dropped_df["zone_label"],
                "Tipo": dropped_df["property_type_label"],
                "Precio original (€)": dropped_df["original_price"],
                "Precio actual (€)": dropped_df["price"],
                "Ahorro (€)": dropped_df["price_drop_amount"],
                "Bajada (%)": dropped_df["price_drop_pct"],
                "Registros": dropped_df["history_count"],
                "Score IA": dropped_df["opportunity_score"],
                "Enlace": dropped_df["url"],
            }
        )
        st.dataframe(
            drops_table,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Precio original (€)": st.column_config.NumberColumn(format="%d €"),
                "Precio actual (€)": st.column_config.NumberColumn(format="%d €"),
                "Ahorro (€)": st.column_config.NumberColumn(format="-%d €"),
                "Bajada (%)": st.column_config.NumberColumn(format="-%.1f%%"),
                "Enlace": st.column_config.LinkColumn("Enlace", display_text="Abrir ↗"),
            },
        )

    st.divider()
    st.subheader("Evolución histórica de precio por anuncio")

    show_all_history = st.checkbox(
        "Permitir seleccionar cualquier anuncio (no solo rebajados)",
        value=dropped_df.empty,
    )
    selectable_df = df if show_all_history else dropped_df
    if selectable_df.empty:
        st.info("No hay anuncios disponibles para graficar su historial.")
        return

    selectable_df = selectable_df.sort_values(
        by=["has_price_drop", "price_drop_pct", "history_count"],
        ascending=[False, False, False],
    )

    option_ids = selectable_df["id"].tolist()
    labels_by_id = {
        int(r["id"]): (
            f"{r['title'][:65]} · {r['zone_label']} · {_format_eur(r['price'])}"
            + (
                f" (📉 -{_format_pct(r['price_drop_pct'], signed=False)})"
                if r["has_price_drop"]
                else f" ({int(r['history_count'])} reg.)"
            )
        )
        for _, r in selectable_df.iterrows()
    }

    selected_id = st.selectbox(
        "Selecciona un anuncio para ver su línea temporal de precios",
        options=option_ids,
        format_func=lambda lid: labels_by_id.get(int(lid), str(lid)),
    )

    selected_row = selectable_df[selectable_df["id"] == selected_id].iloc[0]
    points = selected_row["price_history_points"] or []

    if not points:
        st.info("Este anuncio todavía no tiene registros en el historial de precios.")
        return

    hist_df = pd.DataFrame(points)
    hist_df["recorded_at"] = pd.to_datetime(hist_df["recorded_at"])
    hist_df = hist_df.sort_values("recorded_at")

    fig_hist = go.Figure()
    fig_hist.add_trace(
        go.Scatter(
            x=hist_df["recorded_at"],
            y=hist_df["price"],
            mode="lines+markers+text",
            text=[_format_eur(p) for p in hist_df["price"]],
            textposition="top center",
            line=dict(color="#2563eb", width=3, shape="hv"),
            marker=dict(size=9, color="#1d4ed8"),
            customdata=hist_df["price_per_sqm"].apply(_format_ppsqm),
            hovertemplate=(
                "Fecha: %{x|%d/%m/%Y %H:%M}<br>"
                "Precio: <b>%{y:,.0f} €</b><br>"
                "€/m²: %{customdata}<extra></extra>"
            ),
            name="Precio (€)",
        )
    )

    subtitle = (
        f"Original: {_format_eur(selected_row['original_price'])} → "
        f"Actual: {_format_eur(selected_row['price'])}"
    )
    if selected_row["has_price_drop"]:
        subtitle += f" (Bajada del {_format_pct(selected_row['price_drop_pct'], signed=False)})"

    fig_hist.update_layout(
        title=f"{selected_row['title']}<br><sup>{subtitle}</sup>",
        xaxis_title="Fecha de registro",
        yaxis_title="Precio (€/mes)",
        hovermode="x unified",
        margin=dict(l=10, r=10, t=65, b=10),
    )
    st.plotly_chart(fig_hist, use_container_width=True)


# -----------------------------------------------------------------------------
# Tab 5: ⚙️ Mis Alertas
# -----------------------------------------------------------------------------


def _render_readonly_yaml_expander() -> None:
    """Render a read-only overview of the legacy global `config/searches.yaml`."""
    with st.expander(
        f"📄 Ver alertas globales del sistema (`{SEARCHES_PATH.as_posix()}` · solo lectura)",
        expanded=False,
    ):
        try:
            cfg = load_searches(SEARCHES_PATH)
        except FileNotFoundError:
            st.caption(f"No se encontró `{SEARCHES_PATH.as_posix()}`.")
            return
        except Exception as exc:
            st.warning(f"No se pudo leer `{SEARCHES_PATH.as_posix()}`: {exc}")
            return

        if not cfg.searches:
            st.caption("No hay perfiles globales definidos en `config/searches.yaml`.")
            return

        for profile in cfg.searches:
            status_badge = (
                '<span class="mrm-badge mrm-badge-green">✅ Activa</span>'
                if profile.enabled
                else '<span class="mrm-badge mrm-badge-gray">⏸️ Pausada</span>'
            )
            zones_txt = ", ".join(profile.zones) if profile.zones else "Todas"
            types_txt = (
                ", ".join(PROPERTY_TYPE_LABELS.get(t, t) for t in profile.property_types)
                if profile.property_types
                else "Todos"
            )
            min_p = _format_eur(profile.min_price) if profile.min_price is not None else "Sin mín."
            max_p = _format_eur(profile.max_price) if profile.max_price is not None else "Sin máx."
            sqm_txt = f"≥ {int(profile.min_sqm)} m²" if profile.min_sqm is not None else "Sin mín."
            channels_txt = ", ".join(profile.channels) if profile.channels else "Ninguno"
            seasonal_txt = "Sí" if profile.exclude_seasonal else "No"

            st.markdown(
                f"""
                <div class="mrm-card">
                    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
                        <div class="mrm-title">{_escape(profile.name)}
                            <span style="font-size:0.82rem; font-weight:400; opacity:0.7;">(<code>{_escape(profile.id)}</code>)</span>
                        </div>
                        <div>{status_badge}</div>
                    </div>
                    <div class="mrm-meta" style="margin-top:0.4rem;">
                        <strong>📍 Zonas:</strong> {_escape(zones_txt)}<br/>
                        <strong>🏠 Tipos:</strong> {_escape(types_txt)} &nbsp;|&nbsp;
                        <strong>💶 Precio:</strong> {_escape(min_p)} – {_escape(max_p)} &nbsp;|&nbsp;
                        <strong>📐 Superficie:</strong> {_escape(sqm_txt)}<br/>
                        <strong>✨ Score IA mín.:</strong> {profile.min_opportunity_score} &nbsp;|&nbsp;
                        <strong>🚇 Conectividad mín.:</strong> {profile.min_transit_score} &nbsp;|&nbsp;
                        <strong>⏳ Excluir temporal:</strong> {seasonal_txt} &nbsp;|&nbsp;
                        <strong>📉 Avisar bajada ≥:</strong> {_format_pct(profile.notify_on_price_drop_pct, signed=False)}<br/>
                        <strong>📣 Canales:</strong> {_escape(channels_txt)}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )


def _render_user_alert_card(alert: UserSearchAlert) -> None:
    """Render a single UserSearchAlert card with toggle and delete controls."""
    zones = _parse_json_list(alert.zones_json)
    prop_types = _parse_json_list(alert.property_types_json)
    channels = _parse_json_list(alert.channels_json)

    status_badge = (
        '<span class="mrm-badge mrm-badge-green">✅ Activa</span>'
        if alert.enabled
        else '<span class="mrm-badge mrm-badge-gray">⏸️ Pausada</span>'
    )
    zones_txt = ", ".join(zones) if zones else "Todas las zonas"
    types_txt = (
        ", ".join(PROPERTY_TYPE_LABELS.get(t, t) for t in prop_types)
        if prop_types
        else "Todos los tipos"
    )
    min_p = _format_eur(alert.min_price) if alert.min_price is not None else "Sin mín."
    max_p = _format_eur(alert.max_price) if alert.max_price is not None else "Sin máx."
    sqm_txt = f"≥ {int(alert.min_sqm)} m²" if alert.min_sqm is not None else "Sin mín."
    living_txt = LIVING_ARRANGEMENT_LABELS.get(alert.living_arrangement, "Todos")
    rm_txt = (
        f"Máx. {alert.max_roommates} comp."
        if alert.max_roommates is not None
        else "Sin límite"
    )
    channels_txt = (
        ", ".join(CHANNEL_LABELS.get(ch, ch) for ch in channels)
        if channels
        else "Ninguno"
    )

    feature_badges: list[str] = [
        f'<span class="mrm-badge mrm-badge-violet">🏡 {_escape(living_txt)}</span>'
    ]
    if alert.max_roommates is not None:
        feature_badges.append(
            f'<span class="mrm-badge mrm-badge-gray">👥 {_escape(rm_txt)}</span>'
        )
    if alert.private_bathroom_only:
        feature_badges.append('<span class="mrm-badge mrm-badge-blue">🚿 Baño privado</span>')
    if alert.terrace_only:
        feature_badges.append('<span class="mrm-badge mrm-badge-green">🌿 Terraza/Balcón</span>')
    if alert.elevator_only:
        feature_badges.append('<span class="mrm-badge mrm-badge-gray">🛗 Ascensor</span>')
    if alert.furnished_only:
        feature_badges.append('<span class="mrm-badge mrm-badge-gray">🛋️ Amueblado</span>')
    if alert.utilities_included_only:
        feature_badges.append('<span class="mrm-badge mrm-badge-green">💡 Gastos incluidos</span>')
    if alert.exclude_seasonal:
        feature_badges.append('<span class="mrm-badge mrm-badge-amber">⏳ Sin temporal</span>')

    st.markdown(
        f"""
        <div class="mrm-card">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
                <div class="mrm-title">🔔 {_escape(alert.name)}</div>
                <div>{status_badge}</div>
            </div>
            <div style="margin:0.35rem 0 0.45rem 0;">{"".join(feature_badges)}</div>
            <div class="mrm-meta" style="margin-bottom:0;">
                <strong>📍 Zonas:</strong> {_escape(zones_txt)}<br/>
                <strong>🏠 Tipos:</strong> {_escape(types_txt)} &nbsp;|&nbsp;
                <strong>💶 Precio:</strong> {_escape(min_p)} – {_escape(max_p)} &nbsp;|&nbsp;
                <strong>📐 Superficie:</strong> {_escape(sqm_txt)}<br/>
                <strong>✨ Score IA mín.:</strong> {alert.min_opportunity_score} &nbsp;|&nbsp;
                <strong>🚇 Conectividad mín.:</strong> {alert.min_transit_score} &nbsp;|&nbsp;
                <strong>📉 Bajada ≥:</strong> {_format_pct(alert.notify_on_price_drop_pct, signed=False)} &nbsp;|&nbsp;
                <strong>📣 Canales:</strong> {_escape(channels_txt)}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    act_c1, act_c2, _ = st.columns([1.2, 1.1, 3.7])
    with act_c1:
        toggle_label = "⏸️ Desactivar" if alert.enabled else "▶️ Activar"
        if st.button(toggle_label, key=f"toggle_user_alert_{alert.id}", use_container_width=True):
            with session_scope() as session:
                db_alert = session.get(UserSearchAlert, alert.id)
                if db_alert is not None and db_alert.user_id == alert.user_id:
                    db_alert.enabled = not db_alert.enabled
            st.session_state["_alerts_flash_msg"] = (
                f"Alerta «{alert.name}» {'desactivada' if alert.enabled else 'activada'}."
            )
            st.rerun()
    with act_c2:
        if st.button("🗑️ Eliminar", key=f"delete_user_alert_{alert.id}", use_container_width=True):
            with session_scope() as session:
                db_alert = session.get(UserSearchAlert, alert.id)
                if db_alert is not None and db_alert.user_id == alert.user_id:
                    session.delete(db_alert)
            st.session_state["_alerts_flash_msg"] = f"Alerta «{alert.name}» eliminada."
            st.rerun()


def render_tab_alerts(
    auth_user: AuthUser | None,
    listings_df: pd.DataFrame,
) -> None:
    """Render Tab 5: Per-user notification profile & personal search alerts manager."""
    st.subheader("🔔 Mis alertas personalizadas")

    flash_msg = st.session_state.pop("_alerts_flash_msg", None)
    if flash_msg:
        st.success(flash_msg)

    if auth_user is None:
        st.info(
            "👤 **Inicia sesión desde la barra lateral** (en *Cuenta de usuario*) para configurar "
            "tu Telegram/Email de notificaciones y crear tus propias alertas personalizadas.\n\n"
            "Si estás probando en local sin claves de Supabase, puedes usar el botón "
            "**⚡ Entrar como Demo** en un solo clic."
        )
        _render_readonly_yaml_expander()
        return

    # Load profile and alerts from DB
    with session_scope() as session:
        profile = get_or_create_user_profile(
            session,
            user_id=auth_user.id,
            email=auth_user.email,
            display_name=auth_user.display_name,
        )
        profile_telegram = profile.telegram_chat_id or ""
        profile_notif_email = profile.notification_email or auth_user.email
        user_alerts = list_user_alerts(session, auth_user.id)

    # 1. Perfil de notificaciones
    with st.expander("📬 Perfil de notificaciones (Telegram y Email)", expanded=not bool(profile_telegram)):
        st.caption(
            "Configura dónde quieres recibir tus avisos cuando aparezcan oportunidades o bajadas de precio."
        )
        with st.form("user_notification_profile_form"):
            p_col1, p_col2 = st.columns(2)
            with p_col1:
                new_telegram_id = st.text_input(
                    "Telegram Chat ID",
                    value=profile_telegram,
                    placeholder="Ej. 123456789",
                    help="Puedes obtener tu Chat ID escribiendo a @userinfobot en Telegram.",
                )
            with p_col2:
                new_notif_email = st.text_input(
                    "Email de alertas",
                    value=profile_notif_email,
                    placeholder="alertas@ejemplo.com",
                )
            save_profile_btn = st.form_submit_button(
                "💾 Guardar perfil de notificaciones",
                type="primary",
            )

        if save_profile_btn:
            clean_tg = new_telegram_id.strip() or None
            clean_email = new_notif_email.strip().lower() or None
            if clean_email and "@" not in clean_email:
                st.error("Introduce un email de alertas válido.")
            else:
                with session_scope() as session:
                    db_prof = session.get(UserProfile, auth_user.id)
                    if db_prof is None:
                        db_prof = get_or_create_user_profile(
                            session, auth_user.id, auth_user.email, auth_user.display_name
                        )
                    db_prof.telegram_chat_id = clean_tg
                    db_prof.notification_email = clean_email
                st.session_state["_alerts_flash_msg"] = (
                    "Perfil de notificaciones actualizado correctamente."
                )
                st.rerun()

    st.divider()

    # 2. Mis alertas guardadas
    st.markdown(f"### 📋 Mis alertas guardadas ({len(user_alerts)})")
    if not user_alerts:
        st.info(
            "Todavía no tienes alertas guardadas. Usa el formulario de abajo para crear "
            "tu primera alerta personalizada."
        )
    else:
        for alert in user_alerts:
            _render_user_alert_card(alert)

    st.divider()

    # 3. Crear nueva alerta personalizada
    st.markdown("### ➕ Crear nueva alerta personalizada")

    dynamic_zones = (
        sorted(listings_df["zone"].dropna().unique().tolist())
        if len(listings_df) > 0
        else []
    )
    zone_choices = list(MADRID_DEFAULT_ZONES)
    for z in dynamic_zones:
        if z and z not in zone_choices:
            zone_choices.append(z)
    zone_choices = sorted(set(zone_choices))

    with st.form("create_user_alert_form", clear_on_submit=True):
        row1_c1, row1_c2 = st.columns([2, 1.2])
        with row1_c1:
            alert_name = st.text_input(
                "Nombre de la alerta *",
                placeholder="Ej. Estudio con terraza en Chamberí o Retiro",
            )
        with row1_c2:
            alert_living = st.selectbox(
                "Modalidad / Convivencia",
                options=["any", "entire_place", "shared"],
                format_func=lambda v: LIVING_ARRANGEMENT_LABELS.get(v, v),
            )

        row2_c1, row2_c2 = st.columns(2)
        with row2_c1:
            alert_zones = st.multiselect(
                "Zonas de Madrid y alrededores",
                options=zone_choices,
                default=[],
                placeholder="Todas las zonas",
            )
        with row2_c2:
            alert_types = st.multiselect(
                "Tipos de vivienda",
                options=["room", "studio", "1br", "2br", "other"],
                default=[],
                format_func=lambda t: PROPERTY_TYPE_LABELS.get(t, t),
                placeholder="Todos los tipos",
            )

        row3_c1, row3_c2, row3_c3, row3_c4 = st.columns(4)
        with row3_c1:
            alert_min_price = st.number_input(
                "Precio mín. (€/mes)",
                min_value=0,
                max_value=10000,
                value=0,
                step=50,
                help="0 = sin mínimo.",
            )
        with row3_c2:
            alert_max_price = st.number_input(
                "Precio máx. (€/mes)",
                min_value=0,
                max_value=10000,
                value=1200,
                step=50,
                help="0 = sin máximo.",
            )
        with row3_c3:
            alert_min_sqm = st.number_input(
                "Superficie mín. (m²)",
                min_value=0,
                max_value=500,
                value=0,
                step=5,
                help="0 = sin mínimo.",
            )
        with row3_c4:
            alert_max_roommates_opt = st.selectbox(
                "Máx. compañeros",
                options=["Sin límite", "1", "2", "3", "4"],
                index=0,
            )

        st.markdown("**Características obligatorias**")
        feat_c1, feat_c2, feat_c3 = st.columns(3)
        with feat_c1:
            alert_priv_bath = st.checkbox("🚿 Baño privado", value=False)
            alert_furnished = st.checkbox("🛋️ Amueblado", value=False)
        with feat_c2:
            alert_terrace = st.checkbox("🌿 Con terraza / balcón", value=False)
            alert_utilities = st.checkbox("💡 Gastos incluidos", value=False)
        with feat_c3:
            alert_elevator = st.checkbox("🛗 Con ascensor", value=False)
            alert_excl_seasonal = st.checkbox("⏳ Ocultar alquiler temporal", value=True)

        row5_c1, row5_c2, row5_c3 = st.columns(3)
        with row5_c1:
            alert_min_ai = st.slider("Score IA mínimo", min_value=0, max_value=100, value=65, step=5)
        with row5_c2:
            alert_min_transit = st.slider(
                "Score Conectividad mínimo", min_value=0, max_value=100, value=0, step=5
            )
        with row5_c3:
            alert_drop_pct = st.number_input(
                "Avisar si baja al menos (%)",
                min_value=0.0,
                max_value=50.0,
                value=5.0,
                step=1.0,
            )

        alert_channels = st.multiselect(
            "Canales de notificación",
            options=["telegram", "email"],
            default=["telegram"],
            format_func=lambda c: CHANNEL_LABELS.get(c, c),
        )

        create_submitted = st.form_submit_button(
            "✅ Guardar alerta personalizada",
            type="primary",
            use_container_width=True,
        )

    if create_submitted:
        clean_name = alert_name.strip()
        min_p_val = float(alert_min_price) if alert_min_price > 0 else None
        max_p_val = float(alert_max_price) if alert_max_price > 0 else None
        min_sqm_val = float(alert_min_sqm) if alert_min_sqm > 0 else None
        max_rm_val = (
            int(alert_max_roommates_opt)
            if alert_max_roommates_opt != "Sin límite"
            else None
        )

        if not clean_name:
            st.error("El nombre de la alerta es obligatorio.")
        elif min_p_val is not None and max_p_val is not None and min_p_val > max_p_val:
            st.error("El precio mínimo no puede ser superior al precio máximo.")
        elif not alert_channels:
            st.error("Selecciona al menos un canal de notificación (Telegram o Email).")
        else:
            try:
                with session_scope() as session:
                    get_or_create_user_profile(
                        session,
                        user_id=auth_user.id,
                        email=auth_user.email,
                        display_name=auth_user.display_name,
                    )
                    new_alert = UserSearchAlert(
                        user_id=auth_user.id,
                        name=clean_name,
                        enabled=True,
                        zones_json=json.dumps(alert_zones, ensure_ascii=False),
                        property_types_json=json.dumps(alert_types, ensure_ascii=False),
                        min_price=min_p_val,
                        max_price=max_p_val,
                        min_sqm=min_sqm_val,
                        min_opportunity_score=int(alert_min_ai),
                        min_transit_score=int(alert_min_transit),
                        exclude_seasonal=bool(alert_excl_seasonal),
                        living_arrangement=alert_living,
                        max_roommates=max_rm_val,
                        private_bathroom_only=bool(alert_priv_bath),
                        terrace_only=bool(alert_terrace),
                        elevator_only=bool(alert_elevator),
                        furnished_only=bool(alert_furnished),
                        utilities_included_only=bool(alert_utilities),
                        notify_on_price_drop_pct=float(alert_drop_pct),
                        channels_json=json.dumps(alert_channels, ensure_ascii=False),
                    )
                    session.add(new_alert)
                st.session_state["_alerts_flash_msg"] = (
                    f"Alerta «{clean_name}» creada y guardada correctamente."
                )
                st.rerun()
            except Exception as exc:
                st.error(f"No se pudo guardar la alerta: {exc}")

    st.divider()
    _render_readonly_yaml_expander()


# -----------------------------------------------------------------------------
# Tab 6: 👤 Mi Cuenta
# -----------------------------------------------------------------------------


def render_tab_account(
    auth_user: AuthUser,
    user_profile: UserProfile | None,
) -> None:
    """Dedicated account management page: edit name, phone, Telegram, and budget (email locked)."""
    st.subheader("👤 Mi Cuenta")
    mode_label = (
        "🔐 Autenticado con Supabase"
        if auth_user.mode == "supabase"
        else "💻 Cuenta Local"
    )
    st.caption(f"{mode_label} · Gestiona tus datos personales, notificaciones y presupuesto.")

    current_name = (
        (user_profile.display_name if user_profile else None)
        or auth_user.display_name
        or ""
    )
    current_phone = (user_profile.phone_number if user_profile else None) or ""
    current_tg_user = (user_profile.telegram_username if user_profile else None) or ""
    current_tg_chat = (user_profile.telegram_chat_id if user_profile else None) or ""
    current_budget = (
        int(round(user_profile.monthly_budget))
        if user_profile and user_profile.monthly_budget
        else 0
    )

    with st.container(border=True):
        with st.form("account_settings_form"):
            col_a, col_b = st.columns(2)
            with col_a:
                new_name = st.text_input(
                    "Nombre",
                    value=current_name,
                    placeholder="Tu nombre",
                )
                new_phone = st.text_input(
                    "Número de teléfono / Telegram",
                    value=current_phone,
                    placeholder="+34 600 123 456",
                )
                new_budget = st.number_input(
                    "Presupuesto mensual máximo (€/mes)",
                    min_value=0,
                    max_value=10000,
                    value=current_budget,
                    step=50,
                    help="0 = sin presupuesto límite. Destaca automáticamente en verde los pisos dentro de tu presupuesto y activa el filtro rápido en la barra lateral.",
                )

            with col_b:
                st.text_input(
                    "Correo electrónico (no editable)",
                    value=auth_user.email,
                    disabled=True,
                    help="El correo identifica tu cuenta y no puede modificarse.",
                )
                new_tg_user = st.text_input(
                    "Usuario de Telegram",
                    value=f"@{current_tg_user}" if current_tg_user else "",
                    placeholder="@tu_usuario",
                )
                new_tg_chat = st.text_input(
                    "Telegram Chat ID",
                    value=current_tg_chat,
                    placeholder="Ej: 123456789",
                    help="Necesario para recibir mensajes automáticos del bot (puedes obtenerlo con @userinfobot).",
                )

            submitted = st.form_submit_button(
                "💾 Guardar cambios de mi cuenta",
                type="primary",
            )

        if submitted:
            budget_val = float(new_budget) if new_budget > 0 else None
            try:
                with session_scope() as session:
                    get_or_create_user_profile(
                        session,
                        user_id=auth_user.id,
                        email=auth_user.email,
                        display_name=auth_user.display_name,
                    )
                    update_user_profile(
                        session,
                        auth_user.id,
                        display_name=new_name,
                        phone_number=new_phone,
                        telegram_username=new_tg_user,
                        telegram_chat_id=new_tg_chat,
                        monthly_budget=budget_val,
                    )
                st.session_state["auth_user"] = auth_user.model_copy(
                    update={"display_name": new_name.strip() or None}
                )
                st.toast("Cambios de cuenta guardados correctamente.", icon="✅")
                st.rerun()
            except Exception as exc:
                st.error(f"No se pudieron guardar los cambios: {exc}")

    st.divider()
    logout_col, _ = st.columns([1.4, 4.6])
    with logout_col:
        if st.button("🚪 Cerrar sesión", use_container_width=True, key="account_logout_btn"):
            st.session_state.pop("auth_user", None)
            st.rerun()


# -----------------------------------------------------------------------------
# Main Entrypoint
# -----------------------------------------------------------------------------


def main() -> None:
    """Run the MyRentMonitor Madrid Streamlit application."""
    page_icon = str(LOGO_PATH) if LOGO_PATH.exists() else "🏠"
    st.set_page_config(
        page_title="MyRentMonitor Madrid",
        page_icon=page_icon,
        layout="wide",
    )
    inject_custom_css()

    # Ensure DB schema is initialized before auth checks
    try:
        init_db()
    except Exception as exc:
        st.error(f"Error al conectar con la base de datos: {exc}")
        return

    # Mandatory minimalist Login / Register gate before showing the dashboard
    auth_user = _get_current_user()
    if auth_user is None:
        render_auth_gate()
        return

    try:
        listings_df, zone_stats_df, backend_label = load_dashboard_data()
    except Exception as exc:
        st.error(f"Error al cargar datos del panel: {exc}")
        return

    user_profile = _load_user_profile(auth_user)
    monthly_budget = (
        float(user_profile.monthly_budget)
        if user_profile is not None and user_profile.monthly_budget
        else None
    )

    filtered_df, filters_meta = render_sidebar(listings_df, backend_label, user_profile)

    # Header with crisp SVG logo & bold gradient title
    logo_uri = _get_logo_data_uri()
    greeting_name = (
        (user_profile.display_name if user_profile else None)
        or auth_user.display_name
        or auth_user.email.split("@")[0]
    )
    budget_pill = (
        f' · <span class="mrm-badge mrm-badge-green">💸 Presupuesto: {int(round(monthly_budget))} €/mes</span>'
        if monthly_budget is not None
        else ""
    )

    if logo_uri:
        st.markdown(
            f"""
            <div class="mrm-brand-header">
                <img src="{logo_uri}" width="54" height="54" alt="MyRentMonitor Madrid"/>
                <div>
                    <h1 class="mrm-brand-title">MyRentMonitor Madrid</h1>
                    <div style="font-size:0.92rem; opacity:0.82;">
                        Hola, <strong>{_escape(greeting_name)}</strong>{budget_pill} ·
                        Conectividad Metro/Cercanías/Bus + Evaluación IA
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        st.title("🏠 MyRentMonitor Madrid")
        st.caption(
            f"Hola, {greeting_name} · Análisis inteligente del mercado de alquiler en Madrid y alrededores"
        )

    if listings_df.empty:
        st.info(
            "👋 **La base de datos está vacía todavía.**\n\n"
            "Para empezar a explorar el panel, ejecuta en tu terminal:\n"
            "- `myrentmonitor seed-demo` — carga anuncios de demostración en Madrid con historial de precios, conectividad y análisis IA.\n"
            "- `myrentmonitor run` — ejecuta una recolección real desde tus fuentes configuradas."
        )
    elif (listings_df["source"] == "mock_madrid").any():
        st.warning(
            "🧪 **Modo demostración activo:** los anuncios marcados como **DEMO** son datos simulados para probar el dashboard y sus enlaces abren la búsqueda real de esa zona. "
            "Para cargar anuncios reales y vigentes, configura tus credenciales en `.env` (por ejemplo, alertas por Email IMAP, Idealista API o Apify) y ejecuta `myrentmonitor run`."
        )

    saved_map = _load_user_saved_map(auth_user)
    saved_count = len(saved_map)
    saved_tab_label = f"⭐ Guardados ({saved_count})" if saved_count > 0 else "⭐ Guardados"

    tab_opps, tab_saved, tab_trends, tab_map, tab_drops, tab_alerts, tab_account = st.tabs(
        [
            "🔥 Oportunidades",
            saved_tab_label,
            "📈 Tendencias por Zona",
            "🚇 Mapa y Conectividad",
            "📉 Historial de Bajadas",
            "⚙️ Mis Alertas",
            "👤 Mi Cuenta",
        ]
    )

    show_gemini = bool(filters_meta.get("show_gemini_analysis", True))

    with tab_opps:
        render_tab_opportunities(
            filtered_df,
            auth_user=auth_user,
            saved_map=saved_map,
            show_gemini=show_gemini,
            monthly_budget=monthly_budget,
        )

    with tab_saved:
        render_tab_saved(
            listings_df,
            auth_user=auth_user,
            saved_map=saved_map,
            show_gemini=show_gemini,
            monthly_budget=monthly_budget,
        )

    with tab_trends:
        render_tab_trends(filtered_df, zone_stats_df, filters_meta)

    with tab_map:
        render_tab_map_and_transit(filtered_df)

    with tab_drops:
        render_tab_price_drops(filtered_df)

    with tab_alerts:
        render_tab_alerts(auth_user, listings_df)

    with tab_account:
        render_tab_account(auth_user, user_profile)


if __name__ == "__main__":
    main()

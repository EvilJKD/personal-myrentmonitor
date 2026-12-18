"""MyRentMonitor Madrid — Minimalist Editorial Streamlit & Plotly Dashboard."""

from __future__ import annotations

import base64
import html
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import selectinload

from myrentmonitor.auth import (
    AuthUser,
    SupabaseAuthClient,
    is_local_auth_bypass_allowed,
)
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
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
LOGO_PATH = ASSETS_DIR / "logo.png"
FAVICON_PATH = ASSETS_DIR / "favicon.png"

PROPERTY_TYPE_LABELS: dict[str, str] = {
    "room": "Habitación",
    "studio": "Estudio",
    "1br": "1 habitación",
    "2br": "2 habitaciones",
    "other": "Otro",
}

LIVING_ARRANGEMENT_LABELS: dict[str, str] = {
    "any": "Todos",
    "entire_place": "Piso completo",
    "shared": "Piso compartido",
}

CHANNEL_LABELS: dict[str, str] = {
    "telegram": "Telegram",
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
    "Alcalá de Henares",
    "Torrejón de Ardoz",
    "Coslada",
    "Rivas-Vaciamadrid",
    "Boadilla del Monte",
    "Pinto",
    "Parla",
]

DEFAULT_PROPERTY_TYPES: list[str] = ["room", "studio", "1br", "2br"]

MADRID_CENTER_LAT = 40.4168
MADRID_CENTER_LON = -3.7038

EDITORIAL_PALETTE: list[str] = [
    "#C32A21",
    "#19191B",
    "#656569",
    "#4F9160",
    "#DEAB15",
    "#8B5E3C",
]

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
    "available_from",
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
    "source_offers",
    "platform_count",
    "is_multi_platform",
    "price_spread_eur",
    "all_sources",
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


def _extract_fallback_available_from(description: str | None) -> date | None:
    """Fallback parser for `available_from` from stored description text if column is NULL."""
    if not description:
        return None
    iso_m = re.search(
        r"(?:Pr[oó]xima\s+disponibilidad|Disponible\s+desde):\s*(\d{4})-(\d{2})-(\d{2})",
        description,
        re.IGNORECASE,
    )
    if iso_m:
        try:
            return date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        except ValueError:
            return None
    return None


def _format_available_date(val: Any) -> str:
    """Format an available_from date into concise Spanish text."""
    if val is None or pd.isna(val):
        return ""
    if isinstance(val, pd.Timestamp):
        val = val.date()
    if not isinstance(val, date):
        return ""
    months = (
        "ene", "feb", "mar", "abr", "may", "jun",
        "jul", "ago", "sep", "oct", "nov", "dic",
    )
    return f"{val.day} {months[val.month - 1]} {val.year}"


def _escape(text: Any) -> str:
    """Escape arbitrary text for safe HTML rendering."""
    return html.escape("" if text is None else str(text))


@st.cache_data(show_spinner=False)
def _get_logo_data_uri() -> str:
    """Return the transparent application logo encoded as a base64 data URI."""
    if not LOGO_PATH.exists():
        return ""
    mime = "image/svg+xml" if LOGO_PATH.suffix.lower() == ".svg" else "image/png"
    logo_bytes = LOGO_PATH.read_bytes()
    b64 = base64.b64encode(logo_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _apply_editorial_plotly_layout(
    fig: go.Figure,
    *,
    title: str | None = None,
    height: int | None = None,
) -> go.Figure:
    """Apply cohesive brechas.es-inspired editorial styling to a Plotly figure."""
    layout_kwargs: dict[str, Any] = {
        "template": "plotly_white",
        "paper_bgcolor": "#FFFFFF",
        "plot_bgcolor": "#FFFFFF",
        "font": dict(
            family="Inter, -apple-system, BlinkMacSystemFont, Arial, sans-serif",
            color="#19191B",
            size=12,
        ),
        "title_font": dict(
            family="Newsreader, Georgia, serif",
            size=19,
            color="#101012",
        ),
        "xaxis": dict(
            gridcolor="#EFECE6",
            linecolor="#E6E5E4",
            zerolinecolor="#E6E5E4",
            tickfont=dict(color="#56565C"),
        ),
        "yaxis": dict(
            gridcolor="#EFECE6",
            linecolor="#E6E5E4",
            zerolinecolor="#E6E5E4",
            tickfont=dict(color="#56565C"),
        ),
    }
    if title is not None:
        layout_kwargs["title"] = title
    if height is not None:
        layout_kwargs["height"] = height
    fig.update_layout(**layout_kwargs)
    return fig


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
                    selectinload(Listing.source_offers),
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

            avail_val = item.available_from or _extract_fallback_available_from(
                item.description
            )

            raw_offers = list(getattr(item, "source_offers", []) or [])
            active_offers = [o for o in raw_offers if o.is_active]
            offers_pool = active_offers if active_offers else raw_offers
            if offers_pool:
                offers_sorted = sorted(offers_pool, key=lambda o: (o.price, o.source))
                source_offers = [
                    {
                        "source": o.source,
                        "external_id": o.external_id,
                        "url": o.url,
                        "price": float(o.price),
                        "match_confidence": float(o.match_confidence),
                        "match_reason": o.match_reason or "",
                    }
                    for o in offers_sorted
                ]
            else:
                source_offers = [
                    {
                        "source": item.source,
                        "external_id": item.external_id,
                        "url": item.url,
                        "price": float(item.price),
                        "match_confidence": 1.0,
                        "match_reason": "primary",
                    }
                ]

            distinct_sources: list[str] = []
            for off in source_offers:
                if off["source"] not in distinct_sources:
                    distinct_sources.append(off["source"])
            platform_count = len(distinct_sources)
            offer_prices = [off["price"] for off in source_offers]
            price_spread_eur = (
                round(max(offer_prices) - min(offer_prices), 2)
                if platform_count >= 2 and offer_prices
                else 0.0
            )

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
                    "available_from": avail_val,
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
                    "source_offers": source_offers,
                    "platform_count": platform_count,
                    "is_multi_platform": platform_count >= 2,
                    "price_spread_eur": price_spread_eur,
                    "all_sources": distinct_sources,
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
# Editorial Styling (brechas.es reference)
# -----------------------------------------------------------------------------


def inject_custom_css() -> None:
    """Apply clean editorial newspaper-minimalist CSS inspired by brechas.es."""
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,500;0,6..72,600;1,6..72,400&display=swap');

        :root {
            --mrm-bg: #FFFFFF;
            --mrm-surface: #F6F6F5;
            --mrm-hover: #FAFAFA;
            --mrm-ink: #19191B;
            --mrm-ink-strong: #101012;
            --mrm-muted: #656569;
            --mrm-subtle: #56565C;
            --mrm-line: #E6E5E4;
            --mrm-red: #C32A21;
            --mrm-good: #4F9160;
            --mrm-mid: #DEAB15;
            --mrm-low: #F17F30;
            --mrm-sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif;
            --mrm-serif: 'Newsreader', Georgia, 'Times New Roman', serif;
        }

        html, body, [data-testid="stAppViewContainer"], .stApp {
            background-color: var(--mrm-bg) !important;
            color: var(--mrm-ink) !important;
            font-family: var(--mrm-sans) !important;
            -webkit-font-smoothing: antialiased;
        }

        /* Hide sidebar & default Streamlit chrome completely */
        [data-testid="stSidebar"],
        [data-testid="collapsedControl"],
        [data-testid="stSidebarCollapsedControl"],
        #MainMenu,
        footer {
            display: none !important;
        }
        header[data-testid="stHeader"] {
            background: transparent !important;
            height: 0.5rem !important;
        }

        .block-container {
            max-width: 1060px !important;
            margin: 0 auto !important;
            padding-top: 1.4rem !important;
            padding-bottom: 4rem !important;
            padding-left: 1.5rem !important;
            padding-right: 1.5rem !important;
        }

        /* Typography */
        h1, h2, h3, .mrm-serif {
            font-family: var(--mrm-serif) !important;
            color: var(--mrm-ink-strong);
            letter-spacing: -0.03em;
        }

        /* Top bar (brechas.es status strip) */
        .mrm-topbar {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 1rem;
            flex-wrap: wrap;
            padding-bottom: 1.15rem;
            font-size: 0.82rem;
            color: var(--mrm-muted);
            letter-spacing: -0.01em;
        }
        .mrm-topbar-left {
            display: inline-flex;
            align-items: center;
            gap: 0.55rem;
        }
        .mrm-live-dot {
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: var(--mrm-red);
            display: inline-block;
            flex-shrink: 0;
        }
        .mrm-topbar-right {
            display: inline-flex;
            align-items: center;
            gap: 0.75rem;
            color: var(--mrm-subtle);
        }
        .mrm-budget-chip {
            display: inline-block;
            padding: 0.14rem 0.55rem;
            background: var(--mrm-surface);
            border: 1px solid var(--mrm-line);
            border-radius: 6px;
            font-size: 0.78rem;
            font-variant-numeric: tabular-nums;
            color: var(--mrm-ink);
        }

        /* Masthead */
        .mrm-masthead {
            display: flex;
            align-items: center;
            gap: 0.9rem;
            padding: 0.25rem 0 1.4rem 0;
        }
        .mrm-masthead-title {
            font-family: var(--mrm-serif);
            font-size: clamp(2.1rem, 3.6vw, 2.85rem);
            font-weight: 500;
            line-height: 1.08;
            letter-spacing: -0.04em;
            color: var(--mrm-ink-strong);
            margin: 0;
        }
        .mrm-masthead-sub {
            font-family: var(--mrm-serif);
            font-size: 1.08rem;
            color: var(--mrm-muted);
            line-height: 1.4;
            margin-top: 0.25rem;
        }

        /* Editorial section headings */
        .mrm-section-title {
            font-family: var(--mrm-serif);
            font-size: 1.75rem;
            font-weight: 500;
            letter-spacing: -0.03em;
            color: var(--mrm-ink-strong);
            margin: 0.3rem 0 0.2rem 0;
            line-height: 1.15;
        }
        .mrm-section-sub {
            font-size: 0.92rem;
            color: var(--mrm-muted);
            margin-bottom: 1.1rem;
        }

        /* Editorial KPI band (claves style from brechas.es) */
        .mrm-kpi-strip {
            display: grid;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 1.5rem;
            padding: 1.45rem 0;
            margin: 0.75rem 0 1.4rem 0;
            border-top: 1px solid var(--mrm-line);
            border-bottom: 1px solid var(--mrm-line);
        }
        @media (max-width: 760px) {
            .mrm-kpi-strip {
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 1.1rem;
            }
        }
        .mrm-kpi-num {
            font-family: var(--mrm-serif);
            font-size: clamp(2rem, 3.6vw, 2.75rem);
            font-weight: 500;
            line-height: 1.05;
            letter-spacing: -0.04em;
            font-variant-numeric: tabular-nums;
            color: var(--mrm-ink-strong);
            margin-bottom: 0.35rem;
        }
        .mrm-kpi-num.lead {
            color: var(--mrm-red);
        }
        .mrm-kpi-label {
            font-size: 0.85rem;
            color: var(--mrm-ink);
            line-height: 1.35;
            font-weight: 500;
        }
        .mrm-kpi-sub {
            font-size: 0.78rem;
            color: var(--mrm-muted);
            margin-top: 0.15rem;
        }

        /* Tabs: flat editorial underline */
        [data-baseweb="tab-list"] {
            gap: 1.5rem !important;
            border-bottom: 1px solid var(--mrm-line) !important;
            background: transparent !important;
            margin-bottom: 1.1rem !important;
        }
        [data-baseweb="tab"] {
            padding: 0.65rem 0.15rem !important;
            font-family: var(--mrm-sans) !important;
            font-size: 0.9rem !important;
            font-weight: 500 !important;
            color: var(--mrm-muted) !important;
            background: transparent !important;
            border: none !important;
        }
        [data-baseweb="tab"][aria-selected="true"] {
            color: var(--mrm-ink-strong) !important;
            font-weight: 600 !important;
        }
        [data-baseweb="tab-highlight"] {
            background-color: var(--mrm-red) !important;
            height: 2px !important;
        }
        [data-baseweb="tab-border"] {
            display: none !important;
        }

        /* Expander (inline Filters drawer) */
        [data-testid="stExpander"] {
            border: 1px solid var(--mrm-line) !important;
            border-radius: 6px !important;
            background: var(--mrm-bg) !important;
            box-shadow: none !important;
            margin-bottom: 0.9rem !important;
        }
        [data-testid="stExpander"] summary {
            font-size: 0.88rem !important;
            font-weight: 500 !important;
            color: var(--mrm-ink) !important;
            padding: 0.65rem 0.9rem !important;
        }
        [data-testid="stExpander"] summary:hover {
            background: var(--mrm-hover) !important;
        }

        /* Buttons & topbar popover: flat editorial monochrome + red primary */
        .stButton > button,
        .stLinkButton > a,
        [data-testid="stFormSubmitButton"] > button,
        [data-testid="stPopover"] > button {
            border-radius: 6px !important;
            font-family: var(--mrm-sans) !important;
            font-size: 0.83rem !important;
            font-weight: 500 !important;
            box-shadow: none !important;
            transition: border-color 0.14s ease, color 0.14s ease, background-color 0.14s ease, transform 0.08s ease;
        }
        .stButton > button:active {
            transform: scale(0.98);
        }
        .stButton > button[kind="secondary"],
        .stLinkButton > a,
        [data-testid="stPopover"] > button {
            background-color: #FFFFFF !important;
            color: var(--mrm-ink) !important;
            border: 1px solid var(--mrm-line) !important;
        }
        .stButton > button[kind="secondary"]:hover,
        .stLinkButton > a:hover,
        [data-testid="stPopover"] > button:hover {
            border-color: var(--mrm-ink) !important;
            color: var(--mrm-red) !important;
            background-color: var(--mrm-hover) !important;
        }
        .stButton > button[kind="primary"],
        [data-testid="stFormSubmitButton"] > button[kind="primary"] {
            background-color: var(--mrm-ink) !important;
            color: #FFFFFF !important;
            border: 1px solid var(--mrm-ink) !important;
        }
        .stButton > button[kind="primary"]:hover,
        [data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
            background-color: var(--mrm-red) !important;
            border-color: var(--mrm-red) !important;
            color: #FFFFFF !important;
        }

        /* Listing Row (open hairline design) */
        .mrm-row-wrap {
            padding: 1.05rem 0.45rem 0.35rem 0.45rem;
            transition: background-color 0.14s ease;
        }
        .mrm-row-wrap:hover {
            background-color: var(--mrm-hover);
        }
        .mrm-hairline {
            border: none;
            border-top: 1px solid var(--mrm-line);
            margin: 0.55rem 0 0 0;
        }
        .mrm-row-head {
            display: flex;
            align-items: flex-start;
            justify-content: space-between;
            gap: 1rem;
        }
        .mrm-title {
            font-family: var(--mrm-sans);
            font-size: 1.03rem;
            font-weight: 600;
            line-height: 1.32;
            letter-spacing: -0.015em;
            color: var(--mrm-ink-strong);
        }
        .mrm-title a {
            text-decoration: none;
            color: inherit;
        }
        .mrm-title a:hover {
            color: var(--mrm-red);
        }
        .mrm-source-row {
            margin-top: 0.28rem;
            margin-bottom: 0.15rem;
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.38rem;
        }
        .mrm-source-pill {
            display: inline-flex;
            align-items: center;
            gap: 0.36rem;
            padding: 0.13rem 0.55rem 0.13rem 0.38rem;
            border-radius: 999px;
            background: var(--mrm-surface);
            border: 1px solid var(--mrm-line);
            font-size: 0.74rem;
            font-weight: 500;
            color: var(--mrm-ink);
            line-height: 1.25;
            text-decoration: none;
        }
        .mrm-source-pill-link {
            transition: border-color 0.15s ease, background 0.15s ease;
        }
        .mrm-source-pill-link:hover {
            border-color: var(--mrm-ink);
            background: #FFFFFF;
        }
        .mrm-source-pill-best {
            border-color: #2F6840;
            background: #F4F9F5;
            color: #1F4E2E;
            font-weight: 600;
        }
        .mrm-savings-tag {
            font-size: 0.73rem;
            color: #2F6840;
            font-weight: 500;
        }
        .mrm-source-pill img {
            width: 13px;
            height: 13px;
            border-radius: 3px;
            display: block;
            object-fit: contain;
        }
        .mrm-source-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: var(--mrm-muted);
            display: inline-block;
        }
        .mrm-profile-row {
            padding: 0.7rem 0;
            border-bottom: 1px solid var(--mrm-line);
        }
        .mrm-profile-label {
            font-size: 0.77rem;
            color: var(--mrm-muted);
            margin-bottom: 0.15rem;
        }
        .mrm-profile-value {
            font-size: 0.94rem;
            color: var(--mrm-ink-strong);
            font-weight: 500;
            font-variant-numeric: tabular-nums;
        }
        .mrm-price-block {
            text-align: right;
            flex-shrink: 0;
            font-variant-numeric: tabular-nums;
        }
        .mrm-price {
            font-family: var(--mrm-serif);
            font-size: 1.5rem;
            font-weight: 500;
            line-height: 1.05;
            letter-spacing: -0.03em;
            color: var(--mrm-ink-strong);
        }
        .mrm-price-unit {
            font-family: var(--mrm-sans);
            font-size: 0.78rem;
            font-weight: 400;
            color: var(--mrm-muted);
        }
        .mrm-subprice {
            font-size: 0.78rem;
            color: var(--mrm-muted);
            margin-top: 0.15rem;
            font-variant-numeric: tabular-nums;
        }
        .mrm-meta {
            font-size: 0.85rem;
            color: var(--mrm-muted);
            margin-top: 0.3rem;
            line-height: 1.45;
            font-variant-numeric: tabular-nums;
        }

        /* 4-bar signal meter (identical spirit to brechas.es severity bars) */
        .mrm-signals-line {
            display: flex;
            align-items: center;
            flex-wrap: wrap;
            gap: 0.9rem;
            margin-top: 0.55rem;
        }
        .mrm-signal-item {
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            font-size: 0.81rem;
            color: var(--mrm-ink);
            font-weight: 500;
            font-variant-numeric: tabular-nums;
        }
        .mrm-bars {
            display: inline-flex;
            align-items: flex-end;
            gap: 2px;
            height: 13px;
        }
        .mrm-bar {
            width: 3px;
            border-radius: 1px;
            background: #E2E1DF;
        }
        .mrm-bar.b1 { height: 4px; }
        .mrm-bar.b2 { height: 7px; }
        .mrm-bar.b3 { height: 10px; }
        .mrm-bar.b4 { height: 13px; }

        /* Flat micro-tags */
        .mrm-tag {
            display: inline-block;
            padding: 0.14rem 0.5rem;
            border-radius: 5px;
            font-size: 0.75rem;
            font-weight: 500;
            background: var(--mrm-surface);
            color: var(--mrm-subtle);
            border: 1px solid var(--mrm-line);
            font-variant-numeric: tabular-nums;
        }
        .mrm-tag-good {
            color: #2F6840;
            background: #F4F9F5;
            border-color: #D7E8DC;
        }
        .mrm-tag-alert {
            color: var(--mrm-red);
            background: #FDF5F5;
            border-color: #F2D3D0;
        }

        /* Clean transit line (no heavy blue box) */
        .mrm-transit-line {
            font-size: 0.82rem;
            color: var(--mrm-subtle);
            margin-top: 0.45rem;
            line-height: 1.4;
        }
        .mrm-transit-line strong {
            color: var(--mrm-ink);
            font-weight: 500;
        }

        /* Collapsible AI analysis */
        details.mrm-details {
            margin-top: 0.55rem;
            border-top: 1px dashed var(--mrm-line);
            padding-top: 0.45rem;
        }
        details.mrm-details summary {
            cursor: pointer;
            font-size: 0.81rem;
            font-weight: 500;
            color: var(--mrm-muted);
            list-style: none;
            user-select: none;
            display: inline-flex;
            align-items: center;
            gap: 0.35rem;
        }
        details.mrm-details summary::-webkit-details-marker {
            display: none;
        }
        details.mrm-details summary:hover {
            color: var(--mrm-red);
        }
        details.mrm-details summary::before {
            content: "+";
            font-weight: 600;
            display: inline-block;
            width: 0.8rem;
        }
        details.mrm-details[open] summary::before {
            content: "−";
        }
        .mrm-ai-content {
            margin-top: 0.5rem;
            padding: 0.65rem 0.85rem;
            background: var(--mrm-surface);
            border-left: 2px solid var(--mrm-ink);
            font-size: 0.84rem;
            line-height: 1.5;
            color: var(--mrm-ink);
        }
        .mrm-ai-cols {
            display: flex;
            gap: 1.5rem;
            flex-wrap: wrap;
            margin-top: 0.45rem;
        }
        .mrm-ai-col {
            flex: 1;
            min-width: 210px;
        }
        .mrm-ai-col ul {
            margin: 0.25rem 0 0 0;
            padding-left: 1rem;
        }
        .mrm-ai-col li {
            margin-bottom: 0.15rem;
            color: var(--mrm-subtle);
        }

        /* Photo frame + counter */
        .mrm-photo-frame {
            position: relative;
            display: block;
            width: 100%;
            aspect-ratio: 4 / 3;
            border-radius: 6px;
            overflow: hidden;
            border: 1px solid var(--mrm-line);
            background: var(--mrm-surface);
            text-decoration: none;
        }
        .mrm-photo-frame img {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
            transition: transform 0.25s ease;
        }
        .mrm-photo-frame:hover img {
            transform: scale(1.03);
        }
        .mrm-photo-count {
            position: absolute;
            right: 8px;
            bottom: 8px;
            padding: 0.14rem 0.45rem;
            border-radius: 5px;
            background: rgba(25, 25, 27, 0.78);
            color: #FFFFFF;
            font-size: 0.72rem;
            font-weight: 500;
            font-variant-numeric: tabular-nums;
        }
        .mrm-photo-empty {
            width: 100%;
            aspect-ratio: 4 / 3;
            border-radius: 6px;
            border: 1px solid var(--mrm-line);
            background: var(--mrm-surface);
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 0.78rem;
            color: var(--mrm-muted);
        }

        /* Pure CSS fullscreen carousel lightbox */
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
            background: rgba(16, 16, 18, 0.84);
            backdrop-filter: blur(4px);
            cursor: default;
            text-decoration: none;
        }
        .mrm-lb-dialog {
            position: relative;
            z-index: 1;
            max-width: 900px;
            width: 100%;
            background: #19191B;
            color: #FFFFFF;
            border-radius: 8px;
            border: 1px solid rgba(255, 255, 255, 0.12);
            box-shadow: 0 20px 56px rgba(0, 0, 0, 0.5);
            overflow: hidden;
            display: flex;
            flex-direction: column;
        }
        .mrm-lb-header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 1rem;
            padding: 0.75rem 1.05rem;
            border-bottom: 1px solid rgba(255, 255, 255, 0.12);
            font-size: 0.88rem;
            font-weight: 500;
        }
        .mrm-lb-counter {
            font-size: 0.8rem;
            color: #A1A1AA;
            white-space: nowrap;
            font-variant-numeric: tabular-nums;
        }
        .mrm-lb-close {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 30px;
            height: 30px;
            border-radius: 6px;
            background: rgba(255, 255, 255, 0.1);
            color: #FFFFFF !important;
            text-decoration: none !important;
            font-size: 0.95rem;
            font-weight: 600;
        }
        .mrm-lb-close:hover {
            background: var(--mrm-red);
        }
        .mrm-lb-body {
            position: relative;
            display: flex;
            align-items: center;
            justify-content: center;
            background: #101012;
            min-height: 340px;
            max-height: 70vh;
            padding: 0.75rem 3.5rem;
        }
        .mrm-lb-body img {
            max-width: 100%;
            max-height: 66vh;
            object-fit: contain;
            border-radius: 4px;
            display: block;
        }
        .mrm-lb-nav {
            position: absolute;
            top: 50%;
            transform: translateY(-50%);
            width: 40px;
            height: 40px;
            border-radius: 6px;
            background: rgba(25, 25, 27, 0.82);
            border: 1px solid rgba(255, 255, 255, 0.22);
            color: #FFFFFF !important;
            text-decoration: none !important;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.5rem;
            font-weight: 500;
            line-height: 1;
        }
        .mrm-lb-nav:hover {
            background: var(--mrm-red);
            border-color: var(--mrm-red);
        }
        .mrm-lb-prev { left: 0.85rem; }
        .mrm-lb-next { right: 0.85rem; }
        .mrm-lb-thumbs {
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 0.45rem;
            padding: 0.65rem 1rem;
            overflow-x: auto;
            background: #19191B;
            border-top: 1px solid rgba(255, 255, 255, 0.12);
        }
        .mrm-lb-thumb {
            width: 60px;
            height: 42px;
            border-radius: 4px;
            overflow: hidden;
            border: 2px solid transparent;
            opacity: 0.6;
            flex-shrink: 0;
            display: block;
        }
        .mrm-lb-thumb.active, .mrm-lb-thumb:hover {
            border-color: var(--mrm-red);
            opacity: 1;
        }
        .mrm-lb-thumb img {
            width: 100%;
            height: 100%;
            object-fit: cover;
            display: block;
        }

        /* Editorial alert/system rows */
        .mrm-alert-row {
            padding: 0.9rem 0;
            border-bottom: 1px solid var(--mrm-line);
        }
        .mrm-note-banner {
            padding: 0.75rem 1rem;
            background: var(--mrm-surface);
            border-left: 2px solid var(--mrm-ink);
            font-size: 0.86rem;
            color: var(--mrm-ink);
            margin-bottom: 1rem;
        }
        .mrm-note-banner.warn {
            border-left-color: var(--mrm-red);
        }

        /* Clean footer */
        .mrm-footer {
            margin-top: 3rem;
            padding-top: 1.25rem;
            border-top: 1px solid var(--mrm-line);
            font-size: 0.8rem;
            color: var(--mrm-muted);
            display: flex;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 0.5rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


# -----------------------------------------------------------------------------
# Auth & User Session Helpers
# -----------------------------------------------------------------------------


def _get_request_host() -> str | None:
    """Return the HTTP Host header from Streamlit context when available."""
    try:
        headers = getattr(st, "context", None)
        if headers is not None and hasattr(headers, "headers"):
            raw = headers.headers.get("host") or headers.headers.get("Host")
            return str(raw) if raw else None
    except Exception:
        pass
    return None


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
    """Render a minimalist editorial Login / Register screen."""
    settings = get_settings()
    is_supabase = SupabaseAuthClient.is_supabase_configured(settings)
    logo_uri = _get_logo_data_uri()

    st.markdown("<div style='height: 2.5rem;'></div>", unsafe_allow_html=True)
    _, center_col, _ = st.columns([1.15, 1.8, 1.15])

    with center_col:
        logo_img = (
            f'<img src="{logo_uri}" width="48" height="48" alt="MyRentMonitor" '
            f'style="object-fit:contain;" />'
            if logo_uri
            else ""
        )
        st.markdown(
            f"""
            <div style="text-align:center; margin-bottom:1.4rem;">
                <div style="margin-bottom:0.6rem;">{logo_img}</div>
                <h1 class="mrm-masthead-title" style="font-size:2.2rem; text-align:center;">
                    MyRentMonitor
                </h1>
                <div class="mrm-masthead-sub" style="font-size:0.98rem;">
                    Seguimiento del mercado de alquiler en Madrid.
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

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
                        help="Identificador de tu cuenta. No podrá cambiarse después.",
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
                            "Teléfono",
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
                            help="Escribiendo a @userinfobot en Telegram.",
                            key="gate_up_tg_chat",
                        )
                    with col_bud:
                        reg_budget = st.number_input(
                            "Presupuesto mensual (€/mes)",
                            min_value=0,
                            max_value=10000,
                            value=900,
                            step=50,
                            help="0 = sin presupuesto fijado.",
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
                                monthly_budget=budget_val,
                            )
                            st.rerun()

            if is_local_auth_bypass_allowed(
                settings, request_host=_get_request_host()
            ):
                st.markdown(
                    "<hr class='mrm-hairline' style='margin:0.75rem 0;' />",
                    unsafe_allow_html=True,
                )
                if st.button(
                    "Entrar sin cuenta (solo local)",
                    use_container_width=True,
                    key="gate_demo_btn",
                ):
                    demo_user = SupabaseAuthClient.local_sign_in(
                        "demo@myrentmonitor.local", "Usuario Local"
                    )
                    _sync_and_store_user(demo_user, monthly_budget=900.0)
                    st.rerun()


# -----------------------------------------------------------------------------
# Inline Collapsible Filters (no fixed sidebar)
# -----------------------------------------------------------------------------


def _reset_inline_filters(slider_min: int, slider_max: int) -> None:
    """Callback to reset all inline filter widgets to default values."""
    st.session_state["flt_zones"] = []
    st.session_state["flt_types"] = []
    st.session_state["flt_living"] = "Todos"
    st.session_state["flt_roommates"] = "Sin límite"
    st.session_state["flt_price"] = (slider_min, slider_max)
    st.session_state["flt_min_ai"] = 0
    st.session_state["flt_min_transit"] = 0
    st.session_state["flt_use_move_in_date"] = False
    st.session_state["flt_move_in_date"] = date.today()
    st.session_state["flt_only_available"] = True
    st.session_state["flt_private_bath"] = False
    st.session_state["flt_terrace"] = False
    st.session_state["flt_elevator"] = False
    st.session_state["flt_furnished"] = False
    st.session_state["flt_utilities"] = False
    st.session_state["flt_hide_seasonal"] = False
    st.session_state["flt_only_active"] = True
    st.session_state["flt_only_drops"] = False
    st.session_state["flt_only_multi_platform"] = False
    st.session_state["flt_only_budget"] = False
    st.session_state["flt_expand_ai"] = False


def render_inline_filters(
    listings_df: pd.DataFrame,
    user_profile: UserProfile | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Render an inline collapsible filter drawer (no sidebar) and return filtered DataFrame."""
    total_count = len(listings_df)
    user_budget = (
        float(user_profile.monthly_budget)
        if user_profile is not None and user_profile.monthly_budget
        else None
    )

    zone_options = (
        sorted(listings_df["zone_label"].dropna().unique().tolist())
        if total_count > 0
        else []
    )
    existing_types = (
        listings_df["property_type"].dropna().unique().tolist()
        if total_count > 0
        else []
    )
    type_options = list(DEFAULT_PROPERTY_TYPES)
    for t in existing_types:
        if t not in type_options:
            type_options.append(t)

    if total_count > 0:
        raw_min = int(listings_df["price"].min())
        raw_max = int(listings_df["price"].max())
        slider_min = max(0, (raw_min // 50) * 50)
        slider_max = ((raw_max // 50) + 1) * 50
        if slider_max <= slider_min:
            slider_max = slider_min + 100
    else:
        slider_min, slider_max = 0, 3000

    # Compute active filter count for expander summary label
    active_filters = 0
    if st.session_state.get("flt_zones"):
        active_filters += 1
    if st.session_state.get("flt_types"):
        active_filters += 1
    if st.session_state.get("flt_living", "Todos") != "Todos":
        active_filters += 1
    if st.session_state.get("flt_roommates", "Sin límite") != "Sin límite":
        active_filters += 1
    saved_price = st.session_state.get("flt_price")
    if isinstance(saved_price, tuple) and (
        saved_price[0] > slider_min or saved_price[1] < slider_max
    ):
        active_filters += 1
    if st.session_state.get("flt_min_ai", 0) > 0:
        active_filters += 1
    if st.session_state.get("flt_min_transit", 0) > 0:
        active_filters += 1
    if st.session_state.get("flt_use_move_in_date", False):
        active_filters += 1
    for bool_key in (
        "flt_private_bath",
        "flt_terrace",
        "flt_elevator",
        "flt_furnished",
        "flt_utilities",
        "flt_hide_seasonal",
        "flt_only_drops",
        "flt_only_budget",
    ):
        if st.session_state.get(bool_key, False):
            active_filters += 1
    if st.session_state.get("flt_only_active", True) is False:
        active_filters += 1

    expander_label = (
        f"Filtros ({active_filters} activos)" if active_filters > 0 else "Filtros"
    )

    with st.expander(expander_label, expanded=False):
        r1_c1, r1_c2, r1_c3, r1_c4 = st.columns([1.4, 1.2, 1.1, 0.9])
        with r1_c1:
            selected_zone_labels = st.multiselect(
                "Zona / Municipio",
                options=zone_options,
                default=[],
                placeholder="Todas las zonas",
                key="flt_zones",
            )
        with r1_c2:
            selected_types = st.multiselect(
                "Tipo de vivienda",
                options=type_options,
                default=[],
                format_func=lambda t: PROPERTY_TYPE_LABELS.get(t, t),
                placeholder="Todos los tipos",
                key="flt_types",
            )
        with r1_c3:
            living_arrangement = st.selectbox(
                "Modalidad",
                options=["Todos", "Piso completo", "Piso compartido"],
                index=0,
                key="flt_living",
            )
        with r1_c4:
            max_roommates_choice = st.selectbox(
                "Máx. compañeros",
                options=["Sin límite", "1", "2", "3", "4+"],
                index=0,
                key="flt_roommates",
            )

        r2_c1, r2_c2, r2_c3 = st.columns([1.6, 1, 1])
        with r2_c1:
            price_range = st.slider(
                "Rango de precio (€/mes)",
                min_value=slider_min,
                max_value=slider_max,
                value=(slider_min, slider_max),
                step=25,
                key="flt_price",
            )
        with r2_c2:
            min_ai_score = st.slider(
                "Oportunidad mínima",
                min_value=0,
                max_value=100,
                value=0,
                step=5,
                key="flt_min_ai",
            )
        with r2_c3:
            min_transit_score = st.slider(
                "Conectividad mínima",
                min_value=0,
                max_value=100,
                value=0,
                step=5,
                key="flt_min_transit",
            )

        dt_c1, dt_c2, dt_c3 = st.columns([1.2, 1.3, 1.3], vertical_alignment="bottom")
        with dt_c1:
            use_move_in_date = st.checkbox(
                "Filtrar por fecha de entrada",
                value=False,
                key="flt_use_move_in_date",
            )
        with dt_c2:
            move_in_date = st.date_input(
                "Quiero entrar el",
                value=date.today(),
                key="flt_move_in_date",
                disabled=not use_move_in_date,
            )
        with dt_c3:
            only_available_for_date = st.checkbox(
                "Solo disponibles para esa fecha",
                value=True,
                key="flt_only_available",
                disabled=not use_move_in_date,
            )

        cb1, cb2, cb3, cb4 = st.columns(4)
        with cb1:
            only_private_bath = st.checkbox(
                "Baño privado", value=False, key="flt_private_bath"
            )
            only_terrace = st.checkbox(
                "Terraza o balcón", value=False, key="flt_terrace"
            )
        with cb2:
            only_elevator = st.checkbox(
                "Con ascensor", value=False, key="flt_elevator"
            )
            only_furnished = st.checkbox(
                "Amueblado", value=False, key="flt_furnished"
            )
        with cb3:
            only_utilities = st.checkbox(
                "Gastos incluidos", value=False, key="flt_utilities"
            )
            hide_seasonal = st.checkbox(
                "Excluir alquiler temporal", value=False, key="flt_hide_seasonal"
            )
        with cb4:
            only_active = st.checkbox(
                "Solo anuncios activos", value=True, key="flt_only_active"
            )
            only_drops = st.checkbox(
                "Solo bajadas de precio", value=False, key="flt_only_drops"
            )
            only_multi_platform = st.checkbox(
                "Solo en varios portales", value=False, key="flt_only_multi_platform"
            )

        opt_c1, opt_c2, opt_c3 = st.columns([1.4, 1.6, 1.0])
        with opt_c1:
            only_within_budget = False
            if user_budget is not None:
                only_within_budget = st.checkbox(
                    f"Dentro de presupuesto (≤ {int(round(user_budget))} €)",
                    value=False,
                    key="flt_only_budget",
                )
        with opt_c2:
            expand_ai_by_default = st.checkbox(
                "Expandir análisis IA por defecto",
                value=False,
                key="flt_expand_ai",
            )
        with opt_c3:
            st.button(
                "Restablecer filtros",
                use_container_width=True,
                key="flt_reset_btn",
                on_click=_reset_inline_filters,
                args=(slider_min, slider_max),
            )

    filtered = listings_df.copy()
    if len(filtered) > 0:
        if only_active:
            filtered = filtered[filtered["is_active"] == True]  # noqa: E712

        if selected_zone_labels:
            filtered = filtered[filtered["zone_label"].isin(selected_zone_labels)]

        if selected_types:
            filtered = filtered[filtered["property_type"].isin(selected_types)]

        if living_arrangement == "Piso completo":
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

        if only_drops:
            filtered = filtered[filtered["has_price_drop"] == True]  # noqa: E712

        if only_multi_platform:
            filtered = filtered[filtered["is_multi_platform"] == True]  # noqa: E712

        if only_within_budget and user_budget is not None:
            filtered = filtered[filtered["price"] <= user_budget]

        if use_move_in_date and only_available_for_date and move_in_date is not None:
            avail_ts = pd.to_datetime(filtered["available_from"], errors="coerce")
            filtered = filtered[avail_ts.isna() | (avail_ts <= pd.Timestamp(move_in_date))]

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
        "only_drops": only_drops,
        "only_within_budget": only_within_budget,
        "expand_ai_by_default": expand_ai_by_default,
        "move_in_date": move_in_date if use_move_in_date else None,
        "only_available_for_date": (
            only_available_for_date if use_move_in_date else False
        ),
    }
    return filtered, filters_meta


# -----------------------------------------------------------------------------
# Listing Row Rendering & Lightbox
# -----------------------------------------------------------------------------


_SOURCE_META: dict[str, tuple[str, str | None]] = {
    "aluni": ("Aluni", "aluni.net"),
    "badi": ("Badi", "badi.com"),
    "erasmusplay": ("Erasmus Play", "erasmusplay.com"),
    "homiii": ("Homiii", "homiii.com"),
    "madrideasy": ("MadridEasy", "madrideasy.com"),
    "mock_madrid": ("Demo", None),
}


def _build_source_pill_html(
    source: str,
    *,
    price: float | None = None,
    url: str | None = None,
    is_best: bool = False,
) -> str:
    """Render a minimal pill tag with the portal favicon, name, and optional price/link."""
    raw = (source or "").strip().lower()
    label, domain = _SOURCE_META.get(raw, ((source or "Portal").capitalize(), None))
    if domain:
        icon_html = (
            f'<img src="https://www.google.com/s2/favicons?domain={domain}&sz=32" '
            f'alt="{_escape(label)}" loading="lazy" '
            f'onerror="this.style.display=\'none\';" />'
        )
    else:
        icon_html = '<span class="mrm-source-dot"></span>'

    text = _escape(label)
    if price is not None:
        text += f" · {int(round(float(price)))} €"

    classes = ["mrm-source-pill"]
    if url:
        classes.append("mrm-source-pill-link")
    if is_best:
        classes.append("mrm-source-pill-best")
    cls_str = " ".join(classes)

    if url:
        return (
            f'<a class="{cls_str}" href="{_escape(url)}" '
            f'target="_blank" rel="noopener noreferrer">{icon_html}<span>{text}</span></a>'
        )
    return f'<span class="{cls_str}">{icon_html}<span>{text}</span></span>'


def _build_source_offers_row_html(row: pd.Series) -> str:
    """Render single portal pill or multi-portal price comparison pills."""
    offers = row.get("source_offers")
    if not isinstance(offers, list) or len(offers) <= 1:
        return _build_source_pill_html(str(row["source"]))

    ordered = sorted(offers, key=lambda o: (float(o.get("price", 0)), str(o.get("source", ""))))
    min_price = float(ordered[0].get("price", 0))
    pills = [
        _build_source_pill_html(
            str(off.get("source", "")),
            price=float(off.get("price", 0)),
            url=str(off.get("url") or "") or None,
            is_best=(idx == 0 or abs(float(off.get("price", 0)) - min_price) < 0.5),
        )
        for idx, off in enumerate(ordered)
    ]

    p_count = int(row.get("platform_count") or len(ordered))
    spread = float(row.get("price_spread_eur") or 0.0)
    note = f"En {p_count} portales"
    if spread >= 1.0:
        note += f" · Ahorro {int(round(spread))} €/mes"
    pills.append(f'<span class="mrm-savings-tag">{_escape(note)}</span>')
    return "".join(pills)


def _build_signal_meter_html(label: str, score: float | int | None) -> str:
    """Render a 4-bar CSS signal meter like brechas.es severity indicators."""
    if score is None or pd.isna(score):
        return (
            f'<span class="mrm-signal-item" style="color:var(--mrm-muted);">'
            f'<span class="mrm-bars">'
            f'<span class="mrm-bar b1"></span><span class="mrm-bar b2"></span>'
            f'<span class="mrm-bar b3"></span><span class="mrm-bar b4"></span>'
            f"</span>{_escape(label)} N/D</span>"
        )

    val = int(round(float(score)))
    if val >= 78:
        active_bars, color = 4, "#4F9160"
    elif val >= 60:
        active_bars, color = 3, "#DEAB15"
    elif val >= 40:
        active_bars, color = 2, "#F17F30"
    else:
        active_bars, color = 1, "#C32A21"

    bars_html = "".join(
        f'<span class="mrm-bar b{i}" style="{f"background:{color};" if i <= active_bars else ""}"></span>'
        for i in range(1, 5)
    )
    return (
        f'<span class="mrm-signal-item">'
        f'<span class="mrm-bars">{bars_html}</span>'
        f"<span>{_escape(label)} {val}</span>"
        f"</span>"
    )


def _build_transit_line(row: pd.Series) -> str:
    """Format nearest Metro, Cercanías and Bus details into a clean plain-text line."""
    parts: list[str] = []

    metro_name = row.get("nearest_metro_name")
    metro_dist = row.get("nearest_metro_distance_m")
    metro_lines = row.get("nearest_metro_lines")
    if metro_name:
        lines_txt = f" ({_escape(metro_lines)})" if metro_lines else ""
        parts.append(
            f"<strong>Metro</strong> {_escape(metro_name)}{lines_txt} · {_format_distance(metro_dist)}"
        )

    cerc_name = row.get("nearest_cercanias_name")
    cerc_dist = row.get("nearest_cercanias_distance_m")
    if cerc_name:
        parts.append(
            f"<strong>Cercanías</strong> {_escape(cerc_name)} · {_format_distance(cerc_dist)}"
        )

    bus_count = row.get("bus_stops_within_300m")
    bus_dist = row.get("nearest_bus_distance_m")
    if bus_count and int(bus_count) > 0:
        dist_txt = f" ({_format_distance(bus_dist)})" if pd.notna(bus_dist) else ""
        parts.append(f"<strong>Bus</strong> {int(bus_count)} paradas &lt;300 m{dist_txt}")
    elif pd.notna(bus_dist):
        parts.append(f"<strong>Bus</strong> {_format_distance(bus_dist)}")

    if not parts:
        summary = row.get("transit_summary")
        if summary:
            return _escape(summary)
        return "Sin datos de transporte público."

    return " · ".join(parts)


def _build_photo_and_lightbox_html(
    image_urls: list[str], title: str, listing_id: int
) -> str:
    """Build a single clean 4:3 cover photo linked to a pure-CSS fullscreen lightbox."""
    if not image_urls:
        return '<div class="mrm-photo-empty">Sin fotografía</div>'

    total = len(image_urls)
    safe_title = _escape(title)
    cover_url = _escape(image_urls[0])
    counter_html = (
        f'<span class="mrm-photo-count">1 / {total}</span>' if total > 1 else ""
    )

    cover_html = (
        f'<a class="mrm-photo-frame" href="#mrm-lb-{listing_id}-0" '
        f'title="Abrir galería ({total} fotos)">'
        f'<img src="{cover_url}" alt="{safe_title}" loading="lazy" '
        f'onerror="this.onerror=null; this.style.opacity=0;" />'
        f"{counter_html}</a>"
    )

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
            f'<a href="#mrm-lb-close" class="mrm-lb-backdrop" aria-label="Cerrar galería"></a>'
            f'<div class="mrm-lb-dialog">'
            f'<div class="mrm-lb-header">'
            f"<span>{safe_title}</span>"
            f'<div style="display:flex; align-items:center; gap:0.75rem;">'
            f'<span class="mrm-lb-counter">{i + 1} / {total}</span>'
            f'<a href="#mrm-lb-close" class="mrm-lb-close" title="Cerrar">×</a>'
            f"</div>"
            f"</div>"
            f'<div class="mrm-lb-body">'
            f"{nav_html}"
            f'<img src="{safe_url}" alt="{safe_title} - foto {i + 1}" />'
            f"</div>"
            f"{lb_thumbs_html}"
            f"</div>"
            f"</div>"
        )

    return f"{cover_html}{''.join(slides)}"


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
    expand_ai: bool = False,
    monthly_budget: float | None = None,
    move_in_date: date | None = None,
) -> None:
    """Render an open, editorial listing row with 4:3 photo, source pill, and collapsible AI notes."""
    title = _escape(row["title"])
    url = _escape(row["url"])
    zone_label = _escape(row["zone_label"])
    prop_label = _escape(row["property_type_label"])
    source_pill_html = _build_source_offers_row_html(row)

    details: list[str] = [zone_label, prop_label]
    if pd.notna(row["size_sqm"]):
        details.append(f"{int(round(float(row['size_sqm'])))} m²")
    if pd.notna(row["rooms"]):
        details.append(f"{int(row['rooms'])} hab.")
    if pd.notna(row["bathrooms"]):
        details.append(f"{int(row['bathrooms'])} baño(s)")
    if pd.notna(row["floor"]) and str(row["floor"]).strip() and str(row["floor"]).strip().lower() != "nan":
        details.append(f"Planta {_escape(row['floor'])}")
    if row["has_elevator"] is True:
        details.append("Ascensor")
    if row["is_furnished"] is True:
        details.append("Amueblado")
    is_shared = row.get("is_shared")
    max_rm = row.get("max_roommates")
    if is_shared is True or (pd.isna(is_shared) and row["property_type"] == "room"):
        if pd.notna(max_rm) and int(max_rm) > 0:
            details.append(f"Compartido ({int(max_rm)} comp.)")
        else:
            details.append("Compartido")
    elif is_shared is False:
        details.append("Piso completo")
    if row.get("has_private_bathroom") is True and is_shared is not False:
        details.append("Baño privado")
    if row.get("has_terrace") is True:
        details.append("Terraza")

    ai_score = row["opportunity_score"]
    transit_score = row["transit_score"]
    signal_ai = _build_signal_meter_html("Oportunidad", ai_score)
    signal_transit = _build_signal_meter_html("Transporte", transit_score)

    # Concise micro-tags (max 3-4 most meaningful signals, flat monochrome/editorial)
    tags: list[str] = []
    vs_zone = row["price_vs_zone_pct"]
    if pd.notna(vs_zone):
        vs_val = float(vs_zone)
        cls = "mrm-tag-good" if vs_val <= 0 else "mrm-tag-alert"
        tags.append(
            f'<span class="mrm-tag {cls}">{_format_pct(vs_val, signed=True)} vs zona</span>'
        )
    if row["has_price_drop"]:
        tags.append(
            f'<span class="mrm-tag mrm-tag-good">'
            f'Bajada -{_format_pct(row["price_drop_pct"], signed=False)}'
            f"</span>"
        )
    if monthly_budget is not None and monthly_budget > 0 and pd.notna(row["price"]):
        diff = float(row["price"]) - float(monthly_budget)
        if diff <= 0:
            tags.append('<span class="mrm-tag mrm-tag-good">En presupuesto</span>')
        else:
            tags.append(
                f'<span class="mrm-tag mrm-tag-alert">+{int(round(diff))} € sobre presupuesto</span>'
            )
    if row["is_seasonal"] is True:
        tags.append('<span class="mrm-tag mrm-tag-alert">Temporal</span>')
    if row["agency_fee_mentioned"] is True:
        tags.append('<span class="mrm-tag mrm-tag-alert">Comisión agencia</span>')
    if row["utilities_included"] is True:
        tags.append('<span class="mrm-tag">Gastos incluidos</span>')

    raw_avail = row.get("available_from")
    avail_date: date | None = None
    if isinstance(raw_avail, pd.Timestamp):
        avail_date = raw_avail.date()
    elif isinstance(raw_avail, date):
        avail_date = raw_avail

    if avail_date is not None:
        if move_in_date is not None:
            if avail_date <= move_in_date:
                tags.append('<span class="mrm-tag mrm-tag-good">Disponible en tu fecha</span>')
            else:
                tags.append(
                    f'<span class="mrm-tag mrm-tag-alert">No disponible hasta {_format_available_date(avail_date)}</span>'
                )
        elif avail_date <= date.today():
            tags.append('<span class="mrm-tag mrm-tag-good">Disponible ahora</span>')
        else:
            tags.append(
                f'<span class="mrm-tag">Desde {_format_available_date(avail_date)}</span>'
            )
    elif move_in_date is not None:
        tags.append('<span class="mrm-tag">Disponibilidad N/D</span>')

    price_txt = _format_eur(row["price"])
    ppsqm_txt = _format_ppsqm(row["price_per_sqm"])

    raw_images = row.get("image_urls")
    image_urls = (
        [u for u in raw_images if isinstance(u, str) and u.strip()]
        if isinstance(raw_images, list)
        else []
    )
    listing_id = int(row["id"])
    photo_html = _build_photo_and_lightbox_html(
        image_urls, str(row["title"]), listing_id
    )
    transit_html = _build_transit_line(row)

    ai_summary = (row.get("ai_summary") or "").strip()
    pros: list[str] = row.get("ai_pros") or []
    cons: list[str] = row.get("ai_cons") or []
    ai_block_html = ""
    if ai_summary or pros or cons:
        pros_html = "".join(f"<li>+ {_escape(p)}</li>" for p in pros)
        cons_html = "".join(f"<li>− {_escape(c)}</li>" for c in cons)
        cols_html = ""
        if pros_html or cons_html:
            cols_html = (
                '<div class="mrm-ai-cols">'
                + (
                    f'<div class="mrm-ai-col"><strong>A favor</strong><ul>{pros_html}</ul></div>'
                    if pros_html
                    else ""
                )
                + (
                    f'<div class="mrm-ai-col"><strong>A tener en cuenta</strong><ul>{cons_html}</ul></div>'
                    if cons_html
                    else ""
                )
                + "</div>"
            )
        summary_html = f"<div>{_escape(ai_summary)}</div>" if ai_summary else ""
        open_attr = " open" if expand_ai else ""
        ai_block_html = (
            f'<details class="mrm-details"{open_attr}>'
            f"<summary>Ver análisis</summary>"
            f'<div class="mrm-ai-content">{summary_html}{cols_html}</div>'
            f"</details>"
        )

    saved_lists = (saved_map or {}).get(listing_id, {})
    is_favorite = "favorite" in saved_lists
    is_watch_later = "watch_later" in saved_lists

    st.markdown('<div class="mrm-row-wrap">', unsafe_allow_html=True)
    col_media, col_body = st.columns([1.15, 2.85], gap="medium", vertical_alignment="top")

    with col_media:
        st.markdown(photo_html, unsafe_allow_html=True)

    with col_body:
        st.markdown(
            f"""
            <div class="mrm-row-head">
                <div class="mrm-title">
                    <a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a>
                </div>
                <div class="mrm-price-block">
                    <div class="mrm-price">{price_txt}<span class="mrm-price-unit">/mes</span></div>
                    <div class="mrm-subprice">{ppsqm_txt}</div>
                </div>
            </div>
            <div class="mrm-source-row">{source_pill_html}</div>
            <div class="mrm-meta">{" · ".join(details)}</div>
            <div class="mrm-signals-line">
                {signal_ai}
                {signal_transit}
                {"".join(tags[:5])}
            </div>
            <div class="mrm-transit-line">{transit_html}</div>
            {ai_block_html}
            """,
            unsafe_allow_html=True,
        )

        st.markdown("<div style='height:0.45rem;'></div>", unsafe_allow_html=True)
        act_c1, act_c2, act_c3, _ = st.columns([1.0, 1.1, 1.1, 2.4])
        with act_c1:
            if st.button(
                "Guardado" if is_favorite else "Guardar",
                key=f"{key_prefix}_fav_{listing_id}",
                type="primary" if is_favorite else "secondary",
                use_container_width=True,
            ):
                if auth_user is None:
                    st.toast("Inicia sesión para guardar favoritos.")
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
                        "Añadido a favoritos." if added else "Eliminado de favoritos."
                    )
                    st.rerun()

        with act_c2:
            if st.button(
                "En lista" if is_watch_later else "Ver después",
                key=f"{key_prefix}_later_{listing_id}",
                type="primary" if is_watch_later else "secondary",
                use_container_width=True,
            ):
                if auth_user is None:
                    st.toast("Inicia sesión para guardar anuncios.")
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
                        "Guardado para ver después."
                        if added
                        else "Quitado de ver después."
                    )
                    st.rerun()

        with act_c3:
            st.link_button(
                "Abrir anuncio",
                url=str(row["url"]),
                use_container_width=True,
            )

    st.markdown("</div><hr class='mrm-hairline' />", unsafe_allow_html=True)


# -----------------------------------------------------------------------------
# View 1: Explorar
# -----------------------------------------------------------------------------


def render_tab_opportunities(
    df: pd.DataFrame,
    auth_user: AuthUser | None = None,
    saved_map: dict[int, dict[str, str | None]] | None = None,
    expand_ai: bool = False,
    monthly_budget: float | None = None,
    move_in_date: date | None = None,
) -> None:
    """Render View 1: Editorial KPI band and hairline-separated listing rows."""
    if df.empty:
        st.info("No hay anuncios que coincidan con los filtros seleccionados.")
        return

    active_count = int(df["is_active"].sum())
    median_price = df["price"].median()
    valid_ppsqm = df["price_per_sqm"].dropna()
    median_ppsqm = valid_ppsqm.median() if not valid_ppsqm.empty else None
    top_opps = int((df["opportunity_score"].fillna(-1) >= 70).sum())
    recent_drops = int(df["has_price_drop"].sum())

    if monthly_budget is not None and monthly_budget > 0:
        in_budget = int((df["price"] <= monthly_budget).sum())
        third_num = f"{in_budget:,}".replace(",", ".")
        third_lbl = f"dentro de tu presupuesto (≤ {int(round(monthly_budget))} €)"
        third_sub = f"{top_opps} con oportunidad ≥ 70"
    else:
        third_num = _format_ppsqm(median_ppsqm)
        third_lbl = "mediana por metro cuadrado"
        third_sub = f"{top_opps} con oportunidad ≥ 70"

    st.markdown(
        f"""
        <div class="mrm-kpi-strip">
            <div>
                <div class="mrm-kpi-num lead">{active_count:,}</div>
                <div class="mrm-kpi-label">anuncios activos</div>
                <div class="mrm-kpi-sub">según los filtros actuales</div>
            </div>
            <div>
                <div class="mrm-kpi-num">{_format_eur(median_price)}</div>
                <div class="mrm-kpi-label">mediana mensual</div>
                <div class="mrm-kpi-sub">media {_format_eur(df['price'].mean())}</div>
            </div>
            <div>
                <div class="mrm-kpi-num">{third_num}</div>
                <div class="mrm-kpi-label">{third_lbl}</div>
                <div class="mrm-kpi-sub">{third_sub}</div>
            </div>
            <div>
                <div class="mrm-kpi-num">{recent_drops:,}</div>
                <div class="mrm-kpi-label">bajadas detectadas</div>
                <div class="mrm-kpi-sub">en histórico reciente</div>
            </div>
        </div>
        """.replace(",", "."),
        unsafe_allow_html=True,
    )

    ctrl1, ctrl2, ctrl3 = st.columns([2, 1.3, 0.9])
    with ctrl1:
        sort_option = st.selectbox(
            "Ordenar por",
            options=[
                "Oportunidad (mayor a menor)",
                "Precio (menor a mayor)",
                "€/m² (menor a mayor)",
                "Conectividad (mayor a menor)",
                "Diferencia entre portales (€)",
                "Bajada de precio (%)",
                "Más recientes",
            ],
            index=0,
        )
    with ctrl2:
        view_mode = st.radio(
            "Formato",
            options=["Lista editorial", "Tabla"],
            horizontal=True,
        )
    with ctrl3:
        page_options = [n for n in (15, 30, 50, 100) if n < len(df)]
        page_options.append(len(df))
        max_items = st.selectbox(
            "Mostrar",
            options=page_options,
            format_func=lambda n: f"Todos ({n})" if n == len(df) else f"Primeros {n}",
            index=0,
        )

    sorted_df = df.copy()
    if sort_option == "Oportunidad (mayor a menor)":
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
    elif sort_option == "Diferencia entre portales (€)":
        sorted_df = sorted_df.sort_values(
            by=["price_spread_eur", "platform_count", "opportunity_score"],
            ascending=[False, False, False],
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
        f"Mostrando {len(display_df)} de {len(sorted_df)} anuncios."
    )
    st.markdown("<hr class='mrm-hairline' />", unsafe_allow_html=True)

    if view_mode == "Tabla":
        table_df = pd.DataFrame(
            {
                "Título": display_df["title"],
                "Zona": display_df["zone_label"],
                "Tipo": display_df["property_type_label"],
                "Precio (€)": display_df["price"],
                "€/m²": display_df["price_per_sqm"],
                "vs Zona (%)": display_df["price_vs_zone_pct"],
                "Oportunidad": display_df["opportunity_score"],
                "Transporte": display_df["transit_score"],
                "Metro cercano": display_df["nearest_metro_name"].fillna("—"),
                "Temporal": display_df["is_seasonal"].map({True: "Sí", False: "No"}),
                "Gastos incl.": display_df["utilities_included"]
                .map({True: "Sí", False: "No"})
                .fillna("N/D"),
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
                "Oportunidad": st.column_config.NumberColumn(format="%d / 100"),
                "Transporte": st.column_config.NumberColumn(format="%d / 100"),
                "Enlace": st.column_config.LinkColumn("Enlace", display_text="Abrir"),
            },
        )
    else:
        for _, row in display_df.iterrows():
            _render_opportunity_card(
                row,
                auth_user=auth_user,
                saved_map=saved_map,
                key_prefix="opps",
                expand_ai=expand_ai,
                monthly_budget=monthly_budget,
                move_in_date=move_in_date,
            )


# -----------------------------------------------------------------------------
# View 2: Guardados
# -----------------------------------------------------------------------------


def render_tab_saved(
    listings_df: pd.DataFrame,
    auth_user: AuthUser | None,
    saved_map: dict[int, dict[str, str | None]],
    expand_ai: bool = False,
    monthly_budget: float | None = None,
) -> None:
    """Render View 2: Favorites and Watch Later with personal notes."""
    st.markdown('<div class="mrm-section-title">Publicaciones guardadas</div>', unsafe_allow_html=True)

    if auth_user is None:
        st.info("Inicia sesión para guardar anuncios y añadir notas personales.")
        return

    fav_ids = {lid for lid, lists in saved_map.items() if "favorite" in lists}
    later_ids = {lid for lid, lists in saved_map.items() if "watch_later" in lists}
    all_saved_ids = fav_ids | later_ids

    st.markdown(
        f'<div class="mrm-section-sub">{len(all_saved_ids)} guardados en total · {len(fav_ids)} favoritos · {len(later_ids)} para ver después</div>',
        unsafe_allow_html=True,
    )

    if not all_saved_ids or listings_df.empty:
        st.info(
            "Todavía no tienes publicaciones guardadas. Pulsa «Guardar» o «Ver después» en cualquier anuncio de Explorar."
        )
        return

    filter_mode = st.radio(
        "Lista",
        options=["Todos", "Favoritos", "Ver después"],
        horizontal=True,
        key="saved_tab_filter",
        label_visibility="collapsed",
    )

    if filter_mode == "Favoritos":
        target_ids = fav_ids
        note_list_type = "favorite"
    elif filter_mode == "Ver después":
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
    st.markdown("<hr class='mrm-hairline' />", unsafe_allow_html=True)

    for _, row in saved_df.iterrows():
        lid = int(row["id"])
        _render_opportunity_card(
            row,
            auth_user=auth_user,
            saved_map=saved_map,
            key_prefix="saved",
            expand_ai=expand_ai,
            monthly_budget=monthly_budget,
        )

        entry_lists = saved_map.get(lid, {})
        active_list_type = (
            note_list_type
            if (note_list_type and note_list_type in entry_lists)
            else ("favorite" if "favorite" in entry_lists else "watch_later")
        )
        current_note = entry_lists.get(active_list_type) or ""

        note_col, save_col = st.columns([4.5, 1.1])
        with note_col:
            new_note = st.text_input(
                "Nota personal",
                value=current_note,
                placeholder="Añadir nota personal (visita, contacto, fianza...)",
                key=f"saved_note_input_{lid}",
                label_visibility="collapsed",
            )
        with save_col:
            if st.button(
                "Guardar nota",
                key=f"saved_note_btn_{lid}",
                use_container_width=True,
            ):
                with session_scope() as session:
                    update_saved_listing_note(
                        session, auth_user.id, lid, active_list_type, new_note
                    )
                st.toast("Nota guardada.")
                st.rerun()
        st.markdown("<div style='height:0.35rem;'></div>", unsafe_allow_html=True)


# -----------------------------------------------------------------------------
# View 3: Mercado y Mapa (Tendencias + Mapa + Bajadas)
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
    """Render historical price evolution, zone comparison bars, and distributions."""
    st.markdown('<div class="mrm-section-title">Evolución por zona</div>', unsafe_allow_html=True)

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
            "Estadístico",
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
                color_discrete_sequence=EDITORIAL_PALETTE,
                markers=True,
                title=f"Precio mensual ({stat_mode.lower()}, €/mes)",
                labels={
                    "stat_date": "Fecha",
                    price_col: "Precio (€/mes)",
                    "zone": "Zona",
                },
                hover_data={"listing_count": True},
            )
            _apply_editorial_plotly_layout(fig_price)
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
                    color_discrete_sequence=EDITORIAL_PALETTE,
                    markers=True,
                    title=f"Precio por m² ({stat_mode.lower()}, €/m²)",
                    labels={
                        "stat_date": "Fecha",
                        ppsqm_col: "Precio (€/m²)",
                        "zone": "Zona",
                    },
                    hover_data={"listing_count": True},
                )
                _apply_editorial_plotly_layout(fig_ppsqm)
                fig_ppsqm.update_layout(
                    hovermode="x unified",
                    legend_title_text="Zona",
                    margin=dict(l=10, r=10, t=45, b=10),
                )
                st.plotly_chart(fig_ppsqm, use_container_width=True)

    st.markdown("<hr class='mrm-hairline' style='margin:1.5rem 0;' />", unsafe_allow_html=True)
    st.markdown('<div class="mrm-section-title">Comparativa entre zonas</div>', unsafe_allow_html=True)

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

    mono_scale = ["#E6E5E4", "#A1A1AA", "#52525B", "#19191B", "#C32A21"]

    bar_col1, bar_col2 = st.columns(2)
    with bar_col1:
        fig_bar_price = px.bar(
            zone_comp,
            x="zone_label",
            y="median_price",
            color="median_price",
            color_continuous_scale=mono_scale,
            text_auto=".0f",
            title="Precio mediano mensual (€)",
            labels={
                "zone_label": "Zona / Municipio",
                "median_price": "Precio mediano (€)",
                "count": "Anuncios",
            },
            hover_data={"count": True, "median_price": ":.0f"},
        )
        _apply_editorial_plotly_layout(fig_bar_price)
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
            st.info("No hay suficientes datos de m² para calcular €/m² por zona.")
        else:
            fig_bar_sqm = px.bar(
                zone_comp_sqm,
                x="zone_label",
                y="median_ppsqm",
                color="median_ppsqm",
                color_continuous_scale=mono_scale,
                text_auto=".1f",
                title="Precio mediano por m² (€/m²)",
                labels={
                    "zone_label": "Zona / Municipio",
                    "median_ppsqm": "Mediana €/m²",
                    "count": "Anuncios",
                },
                hover_data={"count": True, "median_ppsqm": ":.1f"},
            )
            _apply_editorial_plotly_layout(fig_bar_sqm)
            fig_bar_sqm.update_layout(
                coloraxis_showscale=False,
                xaxis_tickangle=-30,
                margin=dict(l=10, r=10, t=45, b=10),
            )
            st.plotly_chart(fig_bar_sqm, use_container_width=True)

    st.markdown("<hr class='mrm-hairline' style='margin:1.5rem 0;' />", unsafe_allow_html=True)
    st.markdown('<div class="mrm-section-title">Distribución por tipología</div>', unsafe_allow_html=True)

    dist_chart_type = st.radio(
        "Tipo de gráfico",
        options=["Violín", "Caja (Box)"],
        horizontal=True,
        key="dist_chart_type",
    )

    if dist_chart_type == "Violín":
        fig_dist = px.violin(
            df,
            x="property_type_label",
            y="price",
            color="property_type_label",
            color_discrete_sequence=EDITORIAL_PALETTE,
            box=True,
            points="outliers",
            title="Distribución de precios mensuales",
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
            color_discrete_sequence=EDITORIAL_PALETTE,
            points="outliers",
            title="Distribución de precios mensuales",
            labels={
                "property_type_label": "Tipo de vivienda",
                "price": "Precio (€/mes)",
            },
            hover_data=["title", "zone_label", "size_sqm"],
        )

    _apply_editorial_plotly_layout(fig_dist)
    fig_dist.update_layout(
        showlegend=False,
        margin=dict(l=10, r=10, t=45, b=10),
    )
    st.plotly_chart(fig_dist, use_container_width=True)


def _extract_selected_listing_ids(
    map_event: Any, geo_df: pd.DataFrame
) -> list[int]:
    """Extract clicked listing IDs from a Streamlit Plotly selection event."""
    if not map_event:
        return []
    selection = (
        map_event.get("selection")
        if hasattr(map_event, "get")
        else getattr(map_event, "selection", None)
    )
    if not selection:
        return []
    points = (
        selection.get("points")
        if hasattr(selection, "get")
        else getattr(selection, "points", None)
    )
    if not points:
        return []

    selected_ids: list[int] = []
    seen: set[int] = set()
    for pt in points:
        lid: int | None = None
        custom = pt.get("customdata") if isinstance(pt, dict) else None
        if isinstance(custom, (list, tuple)) and len(custom) >= 10:
            try:
                lid = int(custom[9])
            except (TypeError, ValueError):
                lid = None
        if lid is None and isinstance(pt, dict):
            raw_idx = pt.get("point_index")
            if raw_idx is None:
                raw_idx = pt.get("pointIndex")
            if raw_idx is not None:
                try:
                    idx = int(raw_idx)
                    if 0 <= idx < len(geo_df):
                        lid = int(geo_df.iloc[idx]["id"])
                except (TypeError, ValueError, KeyError):
                    lid = None
        if lid is not None and lid not in seen:
            seen.add(lid)
            selected_ids.append(lid)
    return selected_ids


def render_tab_map_and_transit(
    df: pd.DataFrame,
    auth_user: AuthUser | None = None,
    saved_map: dict[int, dict[str, str | None]] | None = None,
    expand_ai: bool = False,
    monthly_budget: float | None = None,
    move_in_date: date | None = None,
) -> None:
    """Render interactive Carto Positron map (click a point to view listing) and Price vs Transit scatter."""
    if df.empty:
        st.info("No hay anuncios filtrados para mostrar en el mapa.")
        return

    st.markdown('<div class="mrm-section-title">Mapa de anuncios</div>', unsafe_allow_html=True)
    st.caption("Haz clic en cualquier punto del mapa para ver la ficha completa del anuncio debajo.")

    geo_df = df.dropna(subset=["latitude", "longitude"]).reset_index(drop=True).copy()
    if geo_df.empty:
        st.info(
            "Ninguno de los anuncios filtrados tiene coordenadas geográficas (`latitude`, `longitude`)."
        )
    else:
        color_choice = st.radio(
            "Colorear por",
            options=["Oportunidad", "Precio (€)", "Conectividad", "€/m²"],
            horizontal=True,
            key="map_color_choice",
        )

        good_to_alert = ["#C32A21", "#DEAB15", "#4F9160"]
        cheap_to_expensive = ["#4F9160", "#DEAB15", "#C32A21"]

        color_map = {
            "Oportunidad": ("opportunity_score", good_to_alert, "Oportunidad"),
            "Precio (€)": ("price", cheap_to_expensive, "Precio (€)"),
            "Conectividad": ("transit_score", good_to_alert, "Conectividad"),
            "€/m²": ("price_per_sqm", cheap_to_expensive, "€/m²"),
        }
        color_col, color_scale, color_label = color_map[color_choice]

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

        plot_color_col = color_col if geo_df[color_col].notna().any() else "price"
        if plot_color_col != color_col:
            color_scale = cheap_to_expensive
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
                "id",
            ],
            zoom=11,
            center={"lat": center_lat or MADRID_CENTER_LAT, "lon": center_lon or MADRID_CENTER_LON},
            map_style="carto-positron",
            height=520,
            labels={plot_color_col: color_label},
        )
        fig_map.update_traces(
            marker=dict(size=11, opacity=0.88),
            hovertemplate=(
                "<b>%{hovertext}</b><br>"
                "Zona: %{customdata[0]} · %{customdata[1]}<br>"
                "Precio: <b>%{customdata[2]}</b> (%{customdata[3]})<br>"
                "Oportunidad: <b>%{customdata[4]}</b> · Transporte: <b>%{customdata[5]}</b><br>"
                "Metro: %{customdata[6]}<br>"
                "Cercanías: %{customdata[7]}<br>"
                "Bus (&lt;300 m): %{customdata[8]} paradas"
                "<extra></extra>"
            ),
        )
        _apply_editorial_plotly_layout(fig_map)
        fig_map.update_layout(
            margin=dict(l=0, r=0, t=10, b=0),
            clickmode="event+select",
        )
        map_event = st.plotly_chart(
            fig_map,
            use_container_width=True,
            key="listings_interactive_map",
            on_select="rerun",
            selection_mode=("points",),
        )

        selected_ids = _extract_selected_listing_ids(map_event, geo_df)
        if selected_ids:
            sel_df = geo_df[geo_df["id"].isin(selected_ids)].copy()
            if not sel_df.empty:
                sel_title = (
                    "Anuncio seleccionado en el mapa"
                    if len(sel_df) == 1
                    else f"{len(sel_df)} anuncios seleccionados en el mapa"
                )
                st.markdown(
                    f'<div class="mrm-section-title" style="margin-top:0.8rem;">{sel_title}</div>',
                    unsafe_allow_html=True,
                )
                for _, sel_row in sel_df.head(10).iterrows():
                    _render_opportunity_card(
                        sel_row,
                        auth_user=auth_user,
                        saved_map=saved_map,
                        key_prefix="map_sel",
                        expand_ai=expand_ai,
                        monthly_budget=monthly_budget,
                        move_in_date=move_in_date,
                    )

    if "is_multi_platform" in df.columns and df["is_multi_platform"].any():
        st.markdown("<hr class='mrm-hairline' style='margin:1.5rem 0;' />", unsafe_allow_html=True)
        st.markdown('<div class="mrm-section-title">Contraste de precios entre portales</div>', unsafe_allow_html=True)
        multi_df = (
            df[df["is_multi_platform"] == True]  # noqa: E712
            .sort_values(by=["price_spread_eur", "platform_count"], ascending=[False, False])
            .copy()
        )
        comp_rows: list[dict[str, Any]] = []
        for _, mrow in multi_df.head(40).iterrows():
            offers = sorted(
                mrow.get("source_offers") or [],
                key=lambda o: float(o.get("price", 0)),
            )
            offers_str = " · ".join(
                f"{_SOURCE_META.get(str(o.get('source', '')).lower(), (str(o.get('source', '')), None))[0]}: {int(round(float(o.get('price', 0))))} €"
                for o in offers
            )
            best_src = (
                _SOURCE_META.get(str(offers[0].get("source", "")).lower(), (str(offers[0].get("source", "")), None))[0]
                if offers
                else str(mrow["source"])
            )
            comp_rows.append(
                {
                    "Anuncio": str(mrow["title"]),
                    "Zona": str(mrow["zone_label"]),
                    "Portales y precios": offers_str,
                    "Más barato": f"{best_src} ({int(round(float(mrow['price'])))} €)",
                    "Ahorro €/mes": round(float(mrow.get("price_spread_eur") or 0.0), 0),
                }
            )
        st.dataframe(
            pd.DataFrame(comp_rows),
            use_container_width=True,
            hide_index=True,
            column_config={
                "Ahorro €/mes": st.column_config.NumberColumn(format="%d €"),
            },
        )

    st.markdown("<hr class='mrm-hairline' style='margin:1.5rem 0;' />", unsafe_allow_html=True)
    st.markdown('<div class="mrm-section-title">Precio frente a conectividad</div>', unsafe_allow_html=True)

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
            "transit_score": "Conectividad (0–100)",
            "price": "Precio (€/mes)",
            "opportunity_score": "Oportunidad",
            "zone_label": "Zona",
            "property_type_label": "Tipo",
            "price_per_sqm": "€/m²",
            "nearest_metro_name": "Metro cercano",
        },
        "title": "Precio mensual vs. conectividad en transporte público",
    }
    if scatter_color == "opportunity_score":
        scatter_kwargs["color_continuous_scale"] = ["#C32A21", "#DEAB15", "#4F9160"]
    else:
        scatter_kwargs["color_discrete_sequence"] = EDITORIAL_PALETTE

    fig_scatter = px.scatter(transit_df, **scatter_kwargs)
    fig_scatter.update_traces(
        marker=dict(size=10, opacity=0.85, line=dict(width=0.6, color="#FFFFFF"))
    )

    med_transit = float(transit_df["transit_score"].median())
    med_price = float(transit_df["price"].median())
    fig_scatter.add_vline(
        x=med_transit, line_dash="dot", line_color="#A1A1AA"
    )
    fig_scatter.add_hline(
        y=med_price, line_dash="dot", line_color="#A1A1AA"
    )
    fig_scatter.add_annotation(
        x=min(98, max(med_transit + 12, float(transit_df["transit_score"].max()) - 5)),
        y=float(transit_df["price"].min()),
        text="Menor precio y alta conectividad",
        showarrow=False,
        font=dict(size=11, color="#2F6840"),
        bgcolor="#F4F9F5",
        bordercolor="#D7E8DC",
        borderpad=4,
    )
    _apply_editorial_plotly_layout(fig_scatter)
    fig_scatter.update_layout(margin=dict(l=10, r=10, t=45, b=10))
    st.plotly_chart(fig_scatter, use_container_width=True)


def render_tab_price_drops(df: pd.DataFrame) -> None:
    """Render properties with price drops and selectable price history chart."""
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
            "No se han detectado bajadas de precio en los anuncios filtrados."
        )
    else:
        top_drop_row = dropped_df.iloc[0]
        st.markdown(
            f"""
            <div class="mrm-kpi-strip" style="grid-template-columns: repeat(3, minmax(0, 1fr));">
                <div>
                    <div class="mrm-kpi-num lead">{len(dropped_df):,}</div>
                    <div class="mrm-kpi-label">anuncios rebajados</div>
                </div>
                <div>
                    <div class="mrm-kpi-num">{_format_pct(-dropped_df['price_drop_pct'].mean(), signed=True)}</div>
                    <div class="mrm-kpi-label">bajada media</div>
                </div>
                <div>
                    <div class="mrm-kpi-num">{_format_pct(-float(top_drop_row['price_drop_pct']), signed=True)}</div>
                    <div class="mrm-kpi-label">mayor bajada</div>
                    <div class="mrm-kpi-sub">−{_format_eur(top_drop_row['price_drop_amount'])} en { _escape(top_drop_row['zone_label']) }</div>
                </div>
            </div>
            """.replace(",", "."),
            unsafe_allow_html=True,
        )

        st.markdown('<div class="mrm-section-title">Listado de bajadas</div>', unsafe_allow_html=True)
        drops_table = pd.DataFrame(
            {
                "Título": dropped_df["title"],
                "Zona": dropped_df["zone_label"],
                "Tipo": dropped_df["property_type_label"],
                "Original (€)": dropped_df["original_price"],
                "Actual (€)": dropped_df["price"],
                "Ahorro (€)": dropped_df["price_drop_amount"],
                "Bajada (%)": dropped_df["price_drop_pct"],
                "Registros": dropped_df["history_count"],
                "Oportunidad": dropped_df["opportunity_score"],
                "Enlace": dropped_df["url"],
            }
        )
        st.dataframe(
            drops_table,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Original (€)": st.column_config.NumberColumn(format="%d €"),
                "Actual (€)": st.column_config.NumberColumn(format="%d €"),
                "Ahorro (€)": st.column_config.NumberColumn(format="-%d €"),
                "Bajada (%)": st.column_config.NumberColumn(format="-%.1f%%"),
                "Enlace": st.column_config.LinkColumn("Enlace", display_text="Abrir"),
            },
        )

    st.markdown("<hr class='mrm-hairline' style='margin:1.5rem 0;' />", unsafe_allow_html=True)
    st.markdown('<div class="mrm-section-title">Serie histórica por anuncio</div>', unsafe_allow_html=True)

    show_all_history = st.checkbox(
        "Incluir anuncios sin bajadas",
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
                f" (-{_format_pct(r['price_drop_pct'], signed=False)})"
                if r["has_price_drop"]
                else f" ({int(r['history_count'])} reg.)"
            )
        )
        for _, r in selectable_df.iterrows()
    }

    selected_id = st.selectbox(
        "Anuncio",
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
            line=dict(color="#C32A21", width=2.5, shape="hv"),
            marker=dict(size=8, color="#19191B"),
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
        subtitle += f" (-{_format_pct(selected_row['price_drop_pct'], signed=False)})"

    _apply_editorial_plotly_layout(fig_hist)
    fig_hist.update_layout(
        title=f"{selected_row['title']}<br><sup>{subtitle}</sup>",
        xaxis_title="Fecha de registro",
        yaxis_title="Precio (€/mes)",
        hovermode="x unified",
        margin=dict(l=10, r=10, t=65, b=10),
    )
    st.plotly_chart(fig_hist, use_container_width=True)


_MARKET_SUBVIEW_TO_PARAM: dict[str, str] = {
    "Tendencias": "tendencias",
    "Mapa y conectividad": "mapa",
    "Historial de bajadas": "bajadas",
}
_PARAM_TO_MARKET_SUBVIEW: dict[str, str] = {
    v: k for k, v in _MARKET_SUBVIEW_TO_PARAM.items()
}


def render_tab_market_and_map(
    df: pd.DataFrame,
    zone_stats_df: pd.DataFrame,
    filters_meta: dict[str, Any],
    auth_user: AuthUser | None = None,
    saved_map: dict[int, dict[str, str | None]] | None = None,
    expand_ai: bool = False,
    monthly_budget: float | None = None,
    move_in_date: date | None = None,
) -> None:
    """Render View 3: Unified Market Trends, Transit Map, and Price Drops."""
    if "market_subview" not in st.session_state:
        qp_sub = str(st.query_params.get("sub", "")).strip().lower()
        st.session_state["market_subview"] = _PARAM_TO_MARKET_SUBVIEW.get(
            qp_sub, "Tendencias"
        )

    section = st.radio(
        "Sección de mercado",
        options=["Tendencias", "Mapa y conectividad", "Historial de bajadas"],
        horizontal=True,
        key="market_subview",
        label_visibility="collapsed",
    )
    sub_param = _MARKET_SUBVIEW_TO_PARAM.get(section, "tendencias")
    if st.query_params.get("sub") != sub_param:
        st.query_params["sub"] = sub_param
    st.markdown("<hr class='mrm-hairline' style='margin:0.5rem 0 1rem 0;' />", unsafe_allow_html=True)

    if section == "Tendencias":
        render_tab_trends(df, zone_stats_df, filters_meta)
    elif section == "Mapa y conectividad":
        render_tab_map_and_transit(
            df,
            auth_user=auth_user,
            saved_map=saved_map,
            expand_ai=expand_ai,
            monthly_budget=monthly_budget,
            move_in_date=move_in_date,
        )
    else:
        render_tab_price_drops(df)


# -----------------------------------------------------------------------------
# View 4: Alertas y Cuenta
# -----------------------------------------------------------------------------


def _render_readonly_yaml_expander() -> None:
    """Render a read-only overview of the global `config/searches.yaml`."""
    with st.expander(
        f"Alertas globales del sistema ({SEARCHES_PATH.as_posix()} · solo lectura)",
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
            status_tag = (
                '<span class="mrm-tag mrm-tag-good">Activa</span>'
                if profile.enabled
                else '<span class="mrm-tag">Pausada</span>'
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
                <div class="mrm-alert-row">
                    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;">
                        <div class="mrm-title">{_escape(profile.name)}
                            <span style="font-size:0.8rem; font-weight:400; color:var(--mrm-muted);">({ _escape(profile.id) })</span>
                        </div>
                        <div>{status_tag}</div>
                    </div>
                    <div class="mrm-meta">
                        Zonas: {_escape(zones_txt)} · Tipos: {_escape(types_txt)} · Precio: {_escape(min_p)} – {_escape(max_p)} · Superficie: {_escape(sqm_txt)}<br/>
                        Oportunidad mín.: {profile.min_opportunity_score} · Conectividad mín.: {profile.min_transit_score} · Excluir temporal: {seasonal_txt} · Bajada ≥ {_format_pct(profile.notify_on_price_drop_pct, signed=False)} · Canales: {_escape(channels_txt)}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )


@st.dialog("Configurar alerta", width="large")
def _open_alert_dialog(
    auth_user: AuthUser,
    zone_choices: list[str],
    alert: UserSearchAlert | None = None,
) -> None:
    """Shared modal dialog for creating or editing a `UserSearchAlert`."""
    is_edit = alert is not None
    existing_zones = _parse_json_list(alert.zones_json) if alert else []
    existing_types = _parse_json_list(alert.property_types_json) if alert else []
    existing_channels = _parse_json_list(alert.channels_json) if alert else ["telegram"]
    merged_zones = sorted(set(zone_choices) | set(existing_zones))

    living_options = ["any", "entire_place", "shared"]
    default_living_idx = (
        living_options.index(alert.living_arrangement)
        if alert and alert.living_arrangement in living_options
        else 0
    )

    rm_options = ["Sin límite", "1", "2", "3", "4"]
    default_rm_idx = (
        rm_options.index(str(alert.max_roommates))
        if alert and alert.max_roommates is not None and str(alert.max_roommates) in rm_options
        else 0
    )

    form_key = f"alert_dialog_form_{alert.id if alert else 'new'}"
    with st.form(form_key):
        r1_c1, r1_c2 = st.columns([2, 1.2])
        with r1_c1:
            alert_name = st.text_input(
                "Nombre de la alerta *",
                value=alert.name if alert else "",
                placeholder="Ej. Estudio con terraza en Chamberí o Retiro",
            )
        with r1_c2:
            alert_living = st.selectbox(
                "Modalidad",
                options=living_options,
                index=default_living_idx,
                format_func=lambda v: LIVING_ARRANGEMENT_LABELS.get(v, v),
            )

        r2_c1, r2_c2 = st.columns(2)
        with r2_c1:
            alert_zones = st.multiselect(
                "Zonas de Madrid y alrededores",
                options=merged_zones,
                default=existing_zones,
                placeholder="Todas las zonas",
            )
        with r2_c2:
            alert_types = st.multiselect(
                "Tipos de vivienda",
                options=["room", "studio", "1br", "2br", "other"],
                default=[t for t in existing_types if t in ("room", "studio", "1br", "2br", "other")],
                format_func=lambda t: PROPERTY_TYPE_LABELS.get(t, t),
                placeholder="Todos los tipos",
            )

        r3_c1, r3_c2, r3_c3, r3_c4 = st.columns(4)
        with r3_c1:
            alert_min_price = st.number_input(
                "Precio mín. (€/mes)",
                min_value=0,
                max_value=10000,
                value=int(alert.min_price) if alert and alert.min_price else 0,
                step=50,
                help="0 = sin mínimo.",
            )
        with r3_c2:
            alert_max_price = st.number_input(
                "Precio máx. (€/mes)",
                min_value=0,
                max_value=10000,
                value=int(alert.max_price) if alert and alert.max_price else 1200,
                step=50,
                help="0 = sin máximo.",
            )
        with r3_c3:
            alert_min_sqm = st.number_input(
                "Superficie mín. (m²)",
                min_value=0,
                max_value=500,
                value=int(alert.min_sqm) if alert and alert.min_sqm else 0,
                step=5,
                help="0 = sin mínimo.",
            )
        with r3_c4:
            alert_max_roommates_opt = st.selectbox(
                "Máx. compañeros",
                options=rm_options,
                index=default_rm_idx,
            )

        st.markdown("**Requisitos**")
        f_c1, f_c2, f_c3 = st.columns(3)
        with f_c1:
            alert_priv_bath = st.checkbox(
                "Baño privado",
                value=bool(alert.private_bathroom_only) if alert else False,
            )
            alert_furnished = st.checkbox(
                "Amueblado",
                value=bool(alert.furnished_only) if alert else False,
            )
        with f_c2:
            alert_terrace = st.checkbox(
                "Con terraza o balcón",
                value=bool(alert.terrace_only) if alert else False,
            )
            alert_utilities = st.checkbox(
                "Gastos incluidos",
                value=bool(alert.utilities_included_only) if alert else False,
            )
        with f_c3:
            alert_elevator = st.checkbox(
                "Con ascensor",
                value=bool(alert.elevator_only) if alert else False,
            )
            alert_excl_seasonal = st.checkbox(
                "Excluir alquiler temporal",
                value=bool(alert.exclude_seasonal) if alert else True,
            )

        r5_c1, r5_c2, r5_c3 = st.columns(3)
        with r5_c1:
            alert_min_ai = st.slider(
                "Oportunidad mínima",
                min_value=0,
                max_value=100,
                value=int(alert.min_opportunity_score) if alert else 65,
                step=5,
            )
        with r5_c2:
            alert_min_transit = st.slider(
                "Conectividad mínima",
                min_value=0,
                max_value=100,
                value=int(alert.min_transit_score) if alert else 0,
                step=5,
            )
        with r5_c3:
            alert_drop_pct = st.number_input(
                "Avisar si baja al menos (%)",
                min_value=0.0,
                max_value=50.0,
                value=float(alert.notify_on_price_drop_pct) if alert else 5.0,
                step=1.0,
            )

        alert_channels = st.multiselect(
            "Canal de notificación",
            options=["telegram"],
            default=[c for c in existing_channels if c == "telegram"] or ["telegram"],
            format_func=lambda c: CHANNEL_LABELS.get(c, c),
        )

        submitted = st.form_submit_button(
            "Guardar cambios" if is_edit else "Crear alerta",
            type="primary",
            use_container_width=True,
        )

    if submitted:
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
            return
        if min_p_val is not None and max_p_val is not None and min_p_val > max_p_val:
            st.error("El precio mínimo no puede ser superior al precio máximo.")
            return
        if not alert_channels:
            st.error("Selecciona al menos un canal de notificación.")
            return

        try:
            with session_scope() as session:
                if is_edit and alert is not None:
                    db_alert = session.get(UserSearchAlert, alert.id)
                    if db_alert is not None and db_alert.user_id == auth_user.id:
                        db_alert.name = clean_name
                        db_alert.zones_json = json.dumps(alert_zones, ensure_ascii=False)
                        db_alert.property_types_json = json.dumps(alert_types, ensure_ascii=False)
                        db_alert.min_price = min_p_val
                        db_alert.max_price = max_p_val
                        db_alert.min_sqm = min_sqm_val
                        db_alert.min_opportunity_score = int(alert_min_ai)
                        db_alert.min_transit_score = int(alert_min_transit)
                        db_alert.exclude_seasonal = bool(alert_excl_seasonal)
                        db_alert.living_arrangement = alert_living
                        db_alert.max_roommates = max_rm_val
                        db_alert.private_bathroom_only = bool(alert_priv_bath)
                        db_alert.terrace_only = bool(alert_terrace)
                        db_alert.elevator_only = bool(alert_elevator)
                        db_alert.furnished_only = bool(alert_furnished)
                        db_alert.utilities_included_only = bool(alert_utilities)
                        db_alert.notify_on_price_drop_pct = float(alert_drop_pct)
                        db_alert.channels_json = json.dumps(alert_channels, ensure_ascii=False)
                    st.session_state["_alerts_flash_msg"] = (
                        f"Alerta «{clean_name}» actualizada."
                    )
                else:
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
                        f"Alerta «{clean_name}» creada."
                    )
            st.rerun()
        except Exception as exc:
            st.error(f"No se pudo guardar la alerta: {exc}")


def _render_editable_profile_field(
    *,
    auth_user: AuthUser,
    field_key: str,
    label: str,
    display_value: str,
    raw_value: str | int,
    placeholder: str = "",
    help_text: str | None = None,
    is_budget: bool = False,
    editable: bool = True,
) -> None:
    """Render a plain editorial profile field row with per-field inline edit button."""
    editing_field = st.session_state.get("editing_profile_field")
    is_editing = editable and (editing_field == field_key)

    if not is_editing:
        val_col, btn_col = st.columns([4.5, 0.85], vertical_alignment="center")
        with val_col:
            safe_val = _escape(display_value) if display_value else '<span style="color:var(--mrm-muted);">Sin configurar</span>'
            st.markdown(
                f'<div class="mrm-profile-row" style="border-bottom:none; padding:0.45rem 0;">'
                f'<div class="mrm-profile-label">{_escape(label)}</div>'
                f'<div class="mrm-profile-value">{safe_val}</div>'
                f"</div>",
                unsafe_allow_html=True,
            )
        with btn_col:
            if editable:
                if st.button(
                    "Editar",
                    icon=":material/edit:",
                    key=f"edit_field_{field_key}",
                    use_container_width=True,
                ):
                    st.session_state["editing_profile_field"] = field_key
                    st.rerun()
        st.markdown("<hr class='mrm-hairline' />", unsafe_allow_html=True)
        return

    with st.form(f"inline_edit_form_{field_key}"):
        if is_budget:
            new_val: Any = st.number_input(
                label,
                min_value=0,
                max_value=10000,
                value=int(raw_value) if raw_value else 0,
                step=50,
                help=help_text,
            )
        else:
            new_val = st.text_input(
                label,
                value=str(raw_value),
                placeholder=placeholder,
                help=help_text,
            )
        s_col, c_col, _ = st.columns([1.0, 1.0, 3.0])
        with s_col:
            saved = st.form_submit_button("Guardar", type="primary", use_container_width=True)
        with c_col:
            cancelled = st.form_submit_button("Cancelar", use_container_width=True)

    if cancelled:
        st.session_state.pop("editing_profile_field", None)
        st.rerun()

    if saved:
        try:
            with session_scope() as session:
                get_or_create_user_profile(
                    session,
                    user_id=auth_user.id,
                    email=auth_user.email,
                    display_name=auth_user.display_name,
                )
                kwargs: dict[str, Any] = {}
                if field_key == "display_name":
                    kwargs["display_name"] = str(new_val)
                elif field_key == "phone_number":
                    kwargs["phone_number"] = str(new_val)
                elif field_key == "telegram_username":
                    kwargs["telegram_username"] = str(new_val)
                elif field_key == "telegram_chat_id":
                    kwargs["telegram_chat_id"] = str(new_val)
                elif field_key == "monthly_budget":
                    kwargs["monthly_budget"] = float(new_val) if int(new_val) > 0 else None

                update_user_profile(session, auth_user.id, **kwargs)

            if field_key == "display_name":
                st.session_state["auth_user"] = auth_user.model_copy(
                    update={"display_name": str(new_val).strip() or None}
                )
            st.session_state.pop("editing_profile_field", None)
            st.toast(f"{label} actualizado.")
            st.rerun()
        except Exception as exc:
            st.error(f"No se pudo actualizar {label}: {exc}")

    st.markdown("<hr class='mrm-hairline' />", unsafe_allow_html=True)


def render_profile_and_alerts_page(
    auth_user: AuthUser,
    user_profile: UserProfile | None,
    listings_df: pd.DataFrame,
) -> None:
    """Dedicated Perfil y Alertas page: 2/3 plain editable account fields + 1/3 alerts with modal."""
    nav_col, _ = st.columns([1.3, 4.7])
    with nav_col:
        if st.button(
            "Volver al panel",
            icon=":material/arrow_back:",
            key="back_to_dashboard_btn",
            use_container_width=True,
        ):
            st.session_state["current_page"] = "dashboard"
            st.session_state.pop("editing_profile_field", None)
            if "page" in st.query_params:
                del st.query_params["page"]
            st.rerun()

    st.markdown(
        '<div class="mrm-section-title" style="font-size:2.1rem; margin-top:0.4rem;">Perfil y Alertas</div>'
        '<div class="mrm-section-sub">Gestiona tus datos de cuenta y configura alertas automáticas por Telegram.</div>',
        unsafe_allow_html=True,
    )

    flash_msg = st.session_state.pop("_alerts_flash_msg", None)
    if flash_msg:
        st.success(flash_msg)

    with session_scope() as session:
        profile = get_or_create_user_profile(
            session,
            user_id=auth_user.id,
            email=auth_user.email,
            display_name=auth_user.display_name,
        )
        session.expunge(profile)
        user_alerts = list_user_alerts(session, auth_user.id)

    dynamic_zones = (
        sorted(listings_df["zone"].dropna().unique().tolist())
        if len(listings_df) > 0
        else []
    )
    zone_choices = sorted(set(MADRID_DEFAULT_ZONES) | {z for z in dynamic_zones if z})

    # 2/3 left (Account details) + 1/3 right (Alerts list + '+' button)
    col_account, col_alerts = st.columns([2, 1], gap="large", vertical_alignment="top")

    with col_account:
        mode_label = (
            "Cuenta Supabase" if auth_user.mode == "supabase" else "Sesión local"
        )
        st.markdown(
            f'<div class="mrm-section-title" style="font-size:1.35rem;">Datos de la cuenta</div>'
            f'<div class="mrm-section-sub" style="margin-bottom:0.6rem;">{_escape(mode_label)}</div>'
            f"<hr class='mrm-hairline' />",
            unsafe_allow_html=True,
        )

        current_name = (profile.display_name or auth_user.display_name or "").strip()
        current_phone = (profile.phone_number or "").strip()
        current_tg_user = (profile.telegram_username or "").strip()
        current_tg_chat = (profile.telegram_chat_id or "").strip()
        current_budget = (
            int(round(profile.monthly_budget))
            if profile.monthly_budget
            else 0
        )

        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="display_name",
            label="Nombre",
            display_value=current_name,
            raw_value=current_name,
            placeholder="Tu nombre",
        )
        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="email",
            label="Correo electrónico",
            display_value=auth_user.email,
            raw_value=auth_user.email,
            editable=False,
        )
        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="phone_number",
            label="Teléfono",
            display_value=current_phone,
            raw_value=current_phone,
            placeholder="+34 600 123 456",
        )
        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="telegram_username",
            label="Usuario de Telegram",
            display_value=f"@{current_tg_user}" if current_tg_user else "",
            raw_value=f"@{current_tg_user}" if current_tg_user else "",
            placeholder="@tu_usuario",
        )
        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="telegram_chat_id",
            label="Telegram Chat ID",
            display_value=current_tg_chat,
            raw_value=current_tg_chat,
            placeholder="Ej. 123456789",
            help_text="Puedes obtenerlo escribiendo a @userinfobot en Telegram.",
        )
        _render_editable_profile_field(
            auth_user=auth_user,
            field_key="monthly_budget",
            label="Presupuesto mensual",
            display_value=f"{current_budget} €/mes" if current_budget > 0 else "",
            raw_value=current_budget,
            help_text="0 = sin presupuesto límite.",
            is_budget=True,
        )

    with col_alerts:
        hdr_col, add_col = st.columns([3.8, 0.85], vertical_alignment="center")
        with hdr_col:
            st.markdown(
                f'<div class="mrm-section-title" style="font-size:1.35rem; margin:0;">Mis Alertas ({len(user_alerts)})</div>',
                unsafe_allow_html=True,
            )
        with add_col:
            if st.button(
                "",
                icon=":material/add:",
                key="add_alert_popup_btn",
                help="Añadir nueva alerta",
                use_container_width=True,
            ):
                _open_alert_dialog(auth_user, zone_choices, alert=None)

        st.markdown("<hr class='mrm-hairline' style='margin-top:0.55rem;' />", unsafe_allow_html=True)

        if not user_alerts:
            st.caption("No tienes alertas todavía. Pulsa + para crear una.")
        else:
            for alert in user_alerts:
                zones = _parse_json_list(alert.zones_json)
                prop_types = _parse_json_list(alert.property_types_json)
                zones_txt = ", ".join(zones[:3]) + ("..." if len(zones) > 3 else "") if zones else "Todas las zonas"
                types_txt = (
                    ", ".join(PROPERTY_TYPE_LABELS.get(t, t) for t in prop_types)
                    if prop_types
                    else "Todos"
                )
                price_txt = (
                    f"hasta {_format_eur(alert.max_price)}"
                    if alert.max_price is not None
                    else "sin máx."
                )
                status_tag = (
                    '<span class="mrm-tag mrm-tag-good">Activa</span>'
                    if alert.enabled
                    else '<span class="mrm-tag">Pausada</span>'
                )

                st.markdown(
                    f"""
                    <div class="mrm-alert-row" style="border-bottom:none; padding-bottom:0.25rem;">
                        <div style="display:flex; justify-content:space-between; align-items:center; gap:0.4rem;">
                            <div class="mrm-title" style="font-size:0.94rem;">{_escape(alert.name)}</div>
                            <div>{status_tag}</div>
                        </div>
                        <div class="mrm-meta" style="font-size:0.8rem; margin-top:0.2rem;">
                            {_escape(zones_txt)} · {_escape(types_txt)} · {_escape(price_txt)}
                        </div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

                ic1, ic2, ic3, _ = st.columns([0.9, 0.9, 0.9, 1.5])
                with ic1:
                    if st.button(
                        "",
                        icon=":material/edit:",
                        key=f"edit_alert_btn_{alert.id}",
                        help="Editar alerta",
                        use_container_width=True,
                    ):
                        _open_alert_dialog(auth_user, zone_choices, alert=alert)
                with ic2:
                    if st.button(
                        "",
                        icon=":material/pause:" if alert.enabled else ":material/play_arrow:",
                        key=f"toggle_user_alert_{alert.id}",
                        help="Pausar alerta" if alert.enabled else "Activar alerta",
                        use_container_width=True,
                    ):
                        with session_scope() as session:
                            db_alert = session.get(UserSearchAlert, alert.id)
                            if db_alert is not None and db_alert.user_id == alert.user_id:
                                db_alert.enabled = not db_alert.enabled
                        st.session_state["_alerts_flash_msg"] = (
                            f"Alerta «{alert.name}» {'pausada' if alert.enabled else 'activada'}."
                        )
                        st.rerun()
                with ic3:
                    if st.button(
                        "",
                        icon=":material/delete:",
                        key=f"delete_user_alert_{alert.id}",
                        help="Eliminar alerta",
                        use_container_width=True,
                    ):
                        with session_scope() as session:
                            db_alert = session.get(UserSearchAlert, alert.id)
                            if db_alert is not None and db_alert.user_id == alert.user_id:
                                session.delete(db_alert)
                        st.session_state["_alerts_flash_msg"] = (
                            f"Alerta «{alert.name}» eliminada."
                        )
                        st.rerun()

                st.markdown("<hr class='mrm-hairline' />", unsafe_allow_html=True)

        st.markdown("<div style='height:0.65rem;'></div>", unsafe_allow_html=True)
        _render_readonly_yaml_expander()


# -----------------------------------------------------------------------------
# Main Entrypoint
# -----------------------------------------------------------------------------


def main() -> None:
    """Run the MyRentMonitor Madrid Streamlit application."""
    page_icon = (
        str(FAVICON_PATH)
        if FAVICON_PATH.exists()
        else (str(LOGO_PATH) if LOGO_PATH.exists() else None)
    )
    st.set_page_config(
        page_title="MyRentMonitor Madrid",
        page_icon=page_icon,
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    inject_custom_css()

    try:
        init_db()
    except Exception as exc:
        st.error(f"Error al conectar con la base de datos: {exc}")
        return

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

    total_count = len(listings_df)
    active_count = int(listings_df["is_active"].sum()) if total_count > 0 else 0
    greeting_name = (
        (user_profile.display_name if user_profile else None)
        or auth_user.display_name
        or auth_user.email.split("@")[0]
    )
    budget_chip = (
        f'<span class="mrm-budget-chip">Presupuesto: {int(round(monthly_budget))} €/mes</span>'
        if monthly_budget is not None
        else ""
    )

    # Minimalist topbar with status, refresh, and user popover menu
    top_left_col, top_refresh_col, top_user_col = st.columns(
        [4.3, 0.85, 1.35], vertical_alignment="center"
    )
    with top_left_col:
        st.markdown(
            f"""
            <div class="mrm-topbar" style="padding-bottom:0;">
                <div class="mrm-topbar-left">
                    <span class="mrm-live-dot"></span>
                    <span>Madrid · {_escape(backend_label)} · {active_count} activos de {total_count}</span>
                    {budget_chip}
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with top_refresh_col:
        if st.button("Actualizar", use_container_width=True, key="topbar_refresh_btn"):
            st.cache_data.clear()
            st.rerun()
    with top_user_col:
        with st.popover(greeting_name, use_container_width=True):
            st.caption(auth_user.email)
            if st.button(
                "Perfil y Alertas",
                use_container_width=True,
                key="nav_profile_alerts_btn",
            ):
                st.session_state["current_page"] = "profile_alerts"
                st.query_params["page"] = "perfil"
                st.rerun()
            if st.button(
                "Cerrar sesión",
                use_container_width=True,
                key="nav_logout_btn",
            ):
                st.session_state.pop("auth_user", None)
                st.session_state["current_page"] = "dashboard"
                st.session_state.pop("editing_profile_field", None)
                if "page" in st.query_params:
                    del st.query_params["page"]
                st.rerun()

    st.markdown("<hr class='mrm-hairline' style='margin:0.65rem 0 0.85rem 0;' />", unsafe_allow_html=True)

    if "current_page" not in st.session_state:
        qp_page = str(st.query_params.get("page", "")).strip().lower()
        st.session_state["current_page"] = (
            "profile_alerts" if qp_page == "perfil" else "dashboard"
        )
    current_page = st.session_state.get("current_page", "dashboard")
    if current_page == "profile_alerts":
        render_profile_and_alerts_page(auth_user, user_profile, listings_df)
        st.markdown(
            """
            <div class="mrm-footer">
                <span>MyRentMonitor Madrid · Homiii, Badi, MadridEasy, Erasmus Play &amp; Aluni · OpenStreetMap Overpass</span>
                <span>Datos actualizados por ejecución del pipeline</span>
            </div>
            """,
            unsafe_allow_html=True,
        )
        return

    # Masthead
    logo_uri = _get_logo_data_uri()
    logo_html = (
        f'<img src="{logo_uri}" width="44" height="44" alt="MyRentMonitor" '
        f'style="object-fit:contain;" />'
        if logo_uri
        else ""
    )
    st.markdown(
        f"""
        <div class="mrm-masthead">
            {logo_html}
            <div>
                <h1 class="mrm-masthead-title">MyRentMonitor</h1>
                <div class="mrm-masthead-sub">
                    Mercado de alquiler en Madrid: habitaciones, estudios y pisos con transporte y análisis.
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if listings_df.empty:
        st.markdown(
            '<div class="mrm-note-banner"><strong>Base de datos vacía.</strong> '
            "Ejecuta <code>myrentmonitor run</code> para ingerir anuncios reales de Homiii, Badi, MadridEasy, Erasmus Play y Aluni, "
            "o <code>myrentmonitor seed-demo</code> para cargar datos de prueba.</div>",
            unsafe_allow_html=True,
        )
    elif (listings_df["source"] == "mock_madrid").any():
        st.markdown(
            '<div class="mrm-note-banner warn"><strong>Modo demostración activo.</strong> '
            "Los anuncios marcados como Demo son datos simulados. Ejecuta <code>myrentmonitor run</code> para cargar anuncios reales.</div>",
            unsafe_allow_html=True,
        )

    # Inline collapsible filter drawer (replaces fixed sidebar)
    filtered_df, filters_meta = render_inline_filters(listings_df, user_profile)

    saved_map = _load_user_saved_map(auth_user)
    saved_count = len(saved_map)
    saved_tab_label = f"Guardados ({saved_count})" if saved_count > 0 else "Guardados"

    tab_options = ["explorar", "guardados", "mercado"]
    tab_labels = {
        "explorar": "Explorar",
        "guardados": saved_tab_label,
        "mercado": "Mercado y Mapa",
    }
    if "main_active_tab" not in st.session_state:
        qp_tab = str(st.query_params.get("tab", "explorar")).strip().lower()
        st.session_state["main_active_tab"] = (
            qp_tab if qp_tab in tab_options else "explorar"
        )

    active_tab = st.segmented_control(
        "Navegación principal",
        options=tab_options,
        format_func=lambda k: tab_labels[k],
        key="main_active_tab",
        label_visibility="collapsed",
    )
    if active_tab not in tab_options:
        active_tab = "explorar"
    if st.query_params.get("tab") != active_tab:
        st.query_params["tab"] = active_tab
    if active_tab != "mercado" and "sub" in st.query_params:
        del st.query_params["sub"]

    st.markdown("<hr class='mrm-hairline' style='margin:0.45rem 0 1rem 0;' />", unsafe_allow_html=True)

    expand_ai = bool(filters_meta.get("expand_ai_by_default", False))
    move_in_date = filters_meta.get("move_in_date")

    if active_tab == "explorar":
        render_tab_opportunities(
            filtered_df,
            auth_user=auth_user,
            saved_map=saved_map,
            expand_ai=expand_ai,
            monthly_budget=monthly_budget,
            move_in_date=move_in_date,
        )
    elif active_tab == "guardados":
        render_tab_saved(
            listings_df,
            auth_user=auth_user,
            saved_map=saved_map,
            expand_ai=expand_ai,
            monthly_budget=monthly_budget,
        )
    else:
        render_tab_market_and_map(
            filtered_df,
            zone_stats_df,
            filters_meta,
            auth_user=auth_user,
            saved_map=saved_map,
            expand_ai=expand_ai,
            monthly_budget=monthly_budget,
            move_in_date=move_in_date,
        )

    st.markdown(
        """
        <div class="mrm-footer">
            <span>MyRentMonitor Madrid · Homiii, Badi, MadridEasy, Erasmus Play &amp; Aluni · OpenStreetMap Overpass</span>
            <span>Datos actualizados por ejecución del pipeline</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()

-- =============================================================================
-- MyRentMonitor v2 — Supabase PostgreSQL Schema & Row Level Security (RLS)
-- Paste into the Supabase SQL Editor to initialize tables and RLS policies.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 1. Core Listings & Market Analytics Tables
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.listings (
    id SERIAL PRIMARY KEY,
    external_id VARCHAR(255) NOT NULL,
    source VARCHAR(64) NOT NULL,
    fingerprint VARCHAR(128) NOT NULL UNIQUE,
    url VARCHAR(1024) NOT NULL,
    title VARCHAR(512) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    property_type VARCHAR(32) NOT NULL DEFAULT 'other',
    zone VARCHAR(128) NOT NULL,
    municipality VARCHAR(128) NOT NULL DEFAULT 'Madrid',
    address VARCHAR(512),
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    price DOUBLE PRECISION NOT NULL,
    size_sqm DOUBLE PRECISION,
    price_per_sqm DOUBLE PRECISION,
    rooms INTEGER,
    bathrooms INTEGER,
    floor VARCHAR(64),
    has_elevator BOOLEAN,
    is_furnished BOOLEAN,
    image_urls_json TEXT NOT NULL DEFAULT '[]',
    is_shared BOOLEAN,
    max_roommates INTEGER,
    has_private_bathroom BOOLEAN,
    has_terrace BOOLEAN,
    available_from DATE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_listings_external_id ON public.listings (external_id);
CREATE INDEX IF NOT EXISTS ix_listings_source ON public.listings (source);
CREATE INDEX IF NOT EXISTS ix_listings_property_type ON public.listings (property_type);
CREATE INDEX IF NOT EXISTS ix_listings_zone ON public.listings (zone);
CREATE INDEX IF NOT EXISTS ix_listings_municipality ON public.listings (municipality);
CREATE INDEX IF NOT EXISTS ix_listings_is_active ON public.listings (is_active);


CREATE TABLE IF NOT EXISTS public.listing_source_offers (
    id SERIAL PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES public.listings(id) ON DELETE CASCADE,
    source VARCHAR(64) NOT NULL,
    external_id VARCHAR(255) NOT NULL,
    url VARCHAR(1024) NOT NULL,
    title VARCHAR(512) NOT NULL DEFAULT '',
    price DOUBLE PRECISION NOT NULL,
    available_from DATE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    match_confidence DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    match_reason VARCHAR(128),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_listing_source_offer UNIQUE (source, external_id)
);

CREATE INDEX IF NOT EXISTS ix_listing_source_offers_listing_id ON public.listing_source_offers (listing_id);
CREATE INDEX IF NOT EXISTS ix_listing_source_offers_source ON public.listing_source_offers (source);
CREATE INDEX IF NOT EXISTS ix_listing_source_offers_external_id ON public.listing_source_offers (external_id);
CREATE INDEX IF NOT EXISTS ix_listing_source_offers_is_active ON public.listing_source_offers (is_active);


CREATE TABLE IF NOT EXISTS public.price_history (
    id SERIAL PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES public.listings(id) ON DELETE CASCADE,
    price DOUBLE PRECISION NOT NULL,
    price_per_sqm DOUBLE PRECISION,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_price_history_listing_id ON public.price_history (listing_id);


CREATE TABLE IF NOT EXISTS public.transit_info (
    id SERIAL PRIMARY KEY,
    listing_id INTEGER NOT NULL UNIQUE REFERENCES public.listings(id) ON DELETE CASCADE,
    transit_score INTEGER NOT NULL,
    nearest_metro_name VARCHAR(255),
    nearest_metro_distance_m DOUBLE PRECISION,
    nearest_metro_lines VARCHAR(255),
    nearest_cercanias_name VARCHAR(255),
    nearest_cercanias_distance_m DOUBLE PRECISION,
    bus_stops_within_300m INTEGER NOT NULL DEFAULT 0,
    nearest_bus_distance_m DOUBLE PRECISION,
    summary TEXT NOT NULL DEFAULT '',
    source VARCHAR(32) NOT NULL DEFAULT 'overpass',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_transit_info_listing_id ON public.transit_info (listing_id);


CREATE TABLE IF NOT EXISTS public.transit_cache (
    cell_key VARCHAR(64) PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


CREATE TABLE IF NOT EXISTS public.ai_evaluations (
    id SERIAL PRIMARY KEY,
    listing_id INTEGER NOT NULL UNIQUE REFERENCES public.listings(id) ON DELETE CASCADE,
    opportunity_score INTEGER NOT NULL,
    is_seasonal BOOLEAN NOT NULL DEFAULT FALSE,
    utilities_included BOOLEAN,
    agency_fee_mentioned BOOLEAN,
    price_vs_zone_pct DOUBLE PRECISION,
    pros TEXT NOT NULL DEFAULT '[]',
    cons TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    model_used VARCHAR(128) NOT NULL,
    evaluated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_ai_evaluations_listing_id ON public.ai_evaluations (listing_id);


CREATE TABLE IF NOT EXISTS public.zone_daily_stats (
    id SERIAL PRIMARY KEY,
    stat_date DATE NOT NULL,
    zone VARCHAR(128) NOT NULL,
    property_type VARCHAR(32) NOT NULL,
    listing_count INTEGER NOT NULL,
    avg_price DOUBLE PRECISION NOT NULL,
    median_price DOUBLE PRECISION NOT NULL,
    avg_price_per_sqm DOUBLE PRECISION,
    median_price_per_sqm DOUBLE PRECISION,
    CONSTRAINT uq_zone_daily_stat UNIQUE (stat_date, zone, property_type)
);

CREATE INDEX IF NOT EXISTS ix_zone_daily_stats_stat_date ON public.zone_daily_stats (stat_date);
CREATE INDEX IF NOT EXISTS ix_zone_daily_stats_zone ON public.zone_daily_stats (zone);
CREATE INDEX IF NOT EXISTS ix_zone_daily_stats_property_type ON public.zone_daily_stats (property_type);


-- -----------------------------------------------------------------------------
-- 2. Multi-User Profiles, Search Alerts & Alert Audit Log
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS public.user_profiles (
    id VARCHAR(64) PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    display_name VARCHAR(120),
    phone_number VARCHAR(40),
    telegram_username VARCHAR(80),
    telegram_chat_id VARCHAR(64),
    notification_email VARCHAR(255),
    monthly_budget DOUBLE PRECISION,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_user_profiles_email ON public.user_profiles (email);


CREATE TABLE IF NOT EXISTS public.user_search_alerts (
    id SERIAL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL REFERENCES public.user_profiles(id) ON DELETE CASCADE,
    name VARCHAR(160) NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    zones_json TEXT NOT NULL DEFAULT '[]',
    property_types_json TEXT NOT NULL DEFAULT '[]',
    min_price DOUBLE PRECISION,
    max_price DOUBLE PRECISION,
    min_sqm DOUBLE PRECISION,
    min_opportunity_score INTEGER NOT NULL DEFAULT 65,
    min_transit_score INTEGER NOT NULL DEFAULT 0,
    exclude_seasonal BOOLEAN NOT NULL DEFAULT TRUE,
    living_arrangement VARCHAR(20) NOT NULL DEFAULT 'any',
    max_roommates INTEGER,
    private_bathroom_only BOOLEAN NOT NULL DEFAULT FALSE,
    terrace_only BOOLEAN NOT NULL DEFAULT FALSE,
    elevator_only BOOLEAN NOT NULL DEFAULT FALSE,
    furnished_only BOOLEAN NOT NULL DEFAULT FALSE,
    utilities_included_only BOOLEAN NOT NULL DEFAULT FALSE,
    notify_on_price_drop_pct DOUBLE PRECISION NOT NULL DEFAULT 5.0,
    channels_json TEXT NOT NULL DEFAULT '["telegram"]',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_user_search_alerts_user_id ON public.user_search_alerts (user_id);


CREATE TABLE IF NOT EXISTS public.sent_alerts (
    id SERIAL PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES public.listings(id) ON DELETE CASCADE,
    user_id VARCHAR(64),
    search_id VARCHAR(128) NOT NULL,
    channel VARCHAR(32) NOT NULL,
    alert_type VARCHAR(32) NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_sent_alerts_listing_id ON public.sent_alerts (listing_id);
CREATE INDEX IF NOT EXISTS ix_sent_alerts_user_id ON public.sent_alerts (user_id);
CREATE INDEX IF NOT EXISTS ix_sent_alerts_search_id ON public.sent_alerts (search_id);


-- -----------------------------------------------------------------------------
-- 3. Row Level Security (RLS)
-- -----------------------------------------------------------------------------

ALTER TABLE public.listings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.listing_source_offers ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.price_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transit_info ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.transit_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_evaluations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.zone_daily_stats ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_search_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sent_alerts ENABLE ROW LEVEL SECURITY;

-- Shared market data: readable by any authenticated Supabase user
DROP POLICY IF EXISTS "listings_select_authenticated" ON public.listings;
CREATE POLICY "listings_select_authenticated"
    ON public.listings FOR SELECT
    TO authenticated
    USING (TRUE);

DROP POLICY IF EXISTS "listing_source_offers_select_authenticated" ON public.listing_source_offers;
CREATE POLICY "listing_source_offers_select_authenticated"
    ON public.listing_source_offers FOR SELECT
    TO authenticated
    USING (TRUE);

DROP POLICY IF EXISTS "price_history_select_authenticated" ON public.price_history;
CREATE POLICY "price_history_select_authenticated"
    ON public.price_history FOR SELECT
    TO authenticated
    USING (TRUE);

DROP POLICY IF EXISTS "transit_info_select_authenticated" ON public.transit_info;
CREATE POLICY "transit_info_select_authenticated"
    ON public.transit_info FOR SELECT
    TO authenticated
    USING (TRUE);

DROP POLICY IF EXISTS "ai_evaluations_select_authenticated" ON public.ai_evaluations;
CREATE POLICY "ai_evaluations_select_authenticated"
    ON public.ai_evaluations FOR SELECT
    TO authenticated
    USING (TRUE);

DROP POLICY IF EXISTS "zone_daily_stats_select_authenticated" ON public.zone_daily_stats;
CREATE POLICY "zone_daily_stats_select_authenticated"
    ON public.zone_daily_stats FOR SELECT
    TO authenticated
    USING (TRUE);

-- User profiles: each user manages only their own profile
DROP POLICY IF EXISTS "user_profiles_select_own" ON public.user_profiles;
CREATE POLICY "user_profiles_select_own"
    ON public.user_profiles FOR SELECT
    TO authenticated
    USING (auth.uid()::text = id);

DROP POLICY IF EXISTS "user_profiles_insert_own" ON public.user_profiles;
CREATE POLICY "user_profiles_insert_own"
    ON public.user_profiles FOR INSERT
    TO authenticated
    WITH CHECK (auth.uid()::text = id);

DROP POLICY IF EXISTS "user_profiles_update_own" ON public.user_profiles;
CREATE POLICY "user_profiles_update_own"
    ON public.user_profiles FOR UPDATE
    TO authenticated
    USING (auth.uid()::text = id)
    WITH CHECK (auth.uid()::text = id);

DROP POLICY IF EXISTS "user_profiles_delete_own" ON public.user_profiles;
CREATE POLICY "user_profiles_delete_own"
    ON public.user_profiles FOR DELETE
    TO authenticated
    USING (auth.uid()::text = id);

-- User search alerts: each user manages only their own alerts
DROP POLICY IF EXISTS "user_search_alerts_select_own" ON public.user_search_alerts;
CREATE POLICY "user_search_alerts_select_own"
    ON public.user_search_alerts FOR SELECT
    TO authenticated
    USING (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_search_alerts_insert_own" ON public.user_search_alerts;
CREATE POLICY "user_search_alerts_insert_own"
    ON public.user_search_alerts FOR INSERT
    TO authenticated
    WITH CHECK (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_search_alerts_update_own" ON public.user_search_alerts;
CREATE POLICY "user_search_alerts_update_own"
    ON public.user_search_alerts FOR UPDATE
    TO authenticated
    USING (auth.uid()::text = user_id)
    WITH CHECK (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_search_alerts_delete_own" ON public.user_search_alerts;
CREATE POLICY "user_search_alerts_delete_own"
    ON public.user_search_alerts FOR DELETE
    TO authenticated
    USING (auth.uid()::text = user_id);

-- Sent alerts: each user can view their own notification history
DROP POLICY IF EXISTS "sent_alerts_select_own" ON public.sent_alerts;
CREATE POLICY "sent_alerts_select_own"
    ON public.sent_alerts FOR SELECT
    TO authenticated
    USING (auth.uid()::text = user_id);

-- ---------------------------------------------------------------------------
-- 9. Per-user saved listings (Favorites & Watch Later)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.user_saved_listings (
    id          BIGSERIAL PRIMARY KEY,
    user_id     VARCHAR(64) NOT NULL REFERENCES public.user_profiles(id) ON DELETE CASCADE,
    listing_id  BIGINT NOT NULL REFERENCES public.listings(id) ON DELETE CASCADE,
    list_type   VARCHAR(32) NOT NULL DEFAULT 'favorite',
    notes       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_user_saved_listing_type UNIQUE (user_id, listing_id, list_type)
);

CREATE INDEX IF NOT EXISTS ix_user_saved_listings_user_id ON public.user_saved_listings (user_id);
CREATE INDEX IF NOT EXISTS ix_user_saved_listings_listing_id ON public.user_saved_listings (listing_id);
CREATE INDEX IF NOT EXISTS ix_user_saved_listings_list_type ON public.user_saved_listings (list_type);

ALTER TABLE public.user_saved_listings ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "user_saved_listings_select_own" ON public.user_saved_listings;
CREATE POLICY "user_saved_listings_select_own"
    ON public.user_saved_listings FOR SELECT
    TO authenticated
    USING (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_saved_listings_insert_own" ON public.user_saved_listings;
CREATE POLICY "user_saved_listings_insert_own"
    ON public.user_saved_listings FOR INSERT
    TO authenticated
    WITH CHECK (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_saved_listings_update_own" ON public.user_saved_listings;
CREATE POLICY "user_saved_listings_update_own"
    ON public.user_saved_listings FOR UPDATE
    TO authenticated
    USING (auth.uid()::text = user_id)
    WITH CHECK (auth.uid()::text = user_id);

DROP POLICY IF EXISTS "user_saved_listings_delete_own" ON public.user_saved_listings;
CREATE POLICY "user_saved_listings_delete_own"
    ON public.user_saved_listings FOR DELETE
    TO authenticated
    USING (auth.uid()::text = user_id);

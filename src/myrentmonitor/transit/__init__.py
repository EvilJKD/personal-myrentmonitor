"""Geospatial geocoding, Overpass transit queries, and accessibility scoring."""

from __future__ import annotations

from myrentmonitor.transit.geocoder import (
    MADRID_ZONE_CENTROIDS,
    geocode_address,
    lookup_zone_centroid,
)
from myrentmonitor.transit.overpass import (
    TransitNetworkIndex,
    compact_overpass_network,
    fetch_madrid_transit_network,
    haversine_m,
    parse_overpass_elements,
    query_nearby_transit,
)
from myrentmonitor.transit.scorer import (
    CACHE_TTL_DAYS,
    MADRID_NETWORK_CACHE_KEY,
    assess_listing_transit,
    compute_transit_score,
    extract_transit_from_text,
    load_or_fetch_madrid_transit_index,
)

__all__ = [
    "CACHE_TTL_DAYS",
    "MADRID_NETWORK_CACHE_KEY",
    "MADRID_ZONE_CENTROIDS",
    "TransitNetworkIndex",
    "assess_listing_transit",
    "compact_overpass_network",
    "compute_transit_score",
    "extract_transit_from_text",
    "fetch_madrid_transit_network",
    "geocode_address",
    "haversine_m",
    "load_or_fetch_madrid_transit_index",
    "lookup_zone_centroid",
    "parse_overpass_elements",
    "query_nearby_transit",
]

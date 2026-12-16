"""Analysis package: market trends, zone benchmarks, and AI opportunity evaluation."""

from myrentmonitor.analysis.gemini_evaluator import (
    HEURISTIC_MODEL_NAME,
    BatchOpportunityItem,
    BatchOpportunityResponse,
    evaluate_and_save,
    evaluate_batch_and_save,
    evaluate_listing,
    evaluate_listing_gemini,
    evaluate_listing_heuristic,
    evaluate_listings_gemini_batch,
    refresh_price_vs_zone_without_ai,
    should_send_to_gemini,
)
from myrentmonitor.analysis.trends import (
    compute_daily_zone_stats,
    compute_price_vs_zone_pct,
    get_zone_benchmark,
)

__all__ = [
    "BatchOpportunityItem",
    "BatchOpportunityResponse",
    "HEURISTIC_MODEL_NAME",
    "compute_daily_zone_stats",
    "compute_price_vs_zone_pct",
    "evaluate_and_save",
    "evaluate_batch_and_save",
    "evaluate_listing",
    "evaluate_listing_gemini",
    "evaluate_listing_heuristic",
    "evaluate_listings_gemini_batch",
    "get_zone_benchmark",
    "refresh_price_vs_zone_without_ai",
    "should_send_to_gemini",
]

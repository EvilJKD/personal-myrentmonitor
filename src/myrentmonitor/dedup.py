"""Cross-platform duplicate detection, address normalization, and offer merging."""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from myrentmonitor.models import (
    Listing,
    ListingSourceOffer,
    PriceHistory,
    RawListing,
    UserSavedListing,
    utcnow,
)

_STREET_PREFIX_RE = re.compile(
    r"^(?:c/|c\.\s*|calle\b|avenida\b|avda\.?|av\.?|paseo\b|plaza\b|pza\.?|"
    r"ronda\b|travesia\b|glorieta\b|camino\b|carrera\b|costanilla\b|corredera\b|pasaje\b)\.?\s*",
    re.IGNORECASE,
)
_LEADING_ARTICLE_RE = re.compile(r"^(?:de|del|la|el|las|los)\b\s+", re.IGNORECASE)
_LINEA_RE = re.compile(r"\(\s*l[ií]neas?\s*:[^)]*\)", re.IGNORECASE)
_POSTCODE_PAREN_RE = re.compile(r"\(\s*\d{5}\s*\)")
_POSTCODE_STANDALONE_RE = re.compile(r"\b28\d{3}\b")
_ROOM_TAG_RE = re.compile(r"[·|-]\s*hab\.?\s*#?\d+.*$", re.IGNORECASE)
_TRAILING_CITY_RE = re.compile(
    r"(?:,\s*|\s+)(?:madrid|espana|spain)\s*$", re.IGNORECASE
)
_FLOOR_NOISE_RE = re.compile(
    r"\b(?:planta|piso|bajo|atico|entresuelo|esc\.?|escalera|puerta|pta\.?|portal)\b.*$",
    re.IGNORECASE,
)
_STREET_NUM_TAIL_RE = re.compile(
    r"(?:,|\s+n[°ºo.]?\s*|\s+)(\d{1,4})(?:\s*[a-z])?(?:\s*[-–/]\s*\d+[a-z]?)?\s*$",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    {
        "a",
        "al",
        "an",
        "and",
        "apartamento",
        "apto",
        "are",
        "at",
        "by",
        "calle",
        "con",
        "de",
        "del",
        "desde",
        "disponible",
        "el",
        "en",
        "es",
        "estudio",
        "flat",
        "for",
        "hab",
        "habitacion",
        "in",
        "is",
        "la",
        "las",
        "los",
        "madrid",
        "mes",
        "month",
        "of",
        "on",
        "or",
        "para",
        "piso",
        "por",
        "privada",
        "room",
        "se",
        "studio",
        "the",
        "to",
        "un",
        "una",
        "with",
        "y",
    }
)

MIN_DUPLICATE_SCORE = 0.75
_MAX_GEO_DISTANCE_M = 400.0
_MAX_PRICE_DIFF_RATIO = 0.35


def _strip_accents_lower(text: str | None) -> str:
    if not text:
        return ""
    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()


def haversine_distance_m(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Return great-circle distance in meters between two WGS84 coordinates."""
    radius_m = 6_371_000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return radius_m * c


def normalize_street_address(address: str | None) -> tuple[str, str | None]:
    """Normalize a Spanish street address into `(street_core, street_number)`.

    Examples:
        "Calle de Fuencarral, 80, 28004 Madrid" -> ("fuencarral", "80")
        "C/ Fuencarral 80, Centro" -> ("fuencarral", "80")
    """
    if not address:
        return "", None

    cleaned = _strip_accents_lower(address)
    cleaned = _LINEA_RE.sub(" ", cleaned)
    cleaned = _ROOM_TAG_RE.sub(" ", cleaned)
    cleaned = _POSTCODE_PAREN_RE.sub(" ", cleaned)
    cleaned = _POSTCODE_STANDALONE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")

    for _ in range(2):
        cleaned = _TRAILING_CITY_RE.sub("", cleaned).strip(" ,.-")

    cleaned = _FLOOR_NOISE_RE.sub("", cleaned).strip(" ,.-")

    # Strip known district names if appended after a comma (e.g. "Calle X, Centro")
    if "," in cleaned:
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]
        if len(parts) >= 2 and parts[-1].isalpha() and not any(ch.isdigit() for ch in parts[-1]):
            if any(ch.isdigit() for ch in " ".join(parts[:-1])) or len(parts[0].split()) >= 2:
                parts = parts[:-1]
        cleaned = ", ".join(parts)

    street_num: str | None = None
    num_match = _STREET_NUM_TAIL_RE.search(cleaned)
    if num_match:
        street_num = num_match.group(1).lstrip("0") or "0"
        cleaned = cleaned[: num_match.start()].strip(" ,.-")

    cleaned = _STREET_PREFIX_RE.sub("", cleaned).strip(" ,.-")
    while True:
        updated = _LEADING_ARTICLE_RE.sub("", cleaned).strip(" ,.-")
        if updated == cleaned:
            break
        cleaned = updated

    street_core = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    street_core = re.sub(r"\s+", " ", street_core).strip()
    return street_core, street_num


def _tokenize_text(text: str) -> set[str]:
    norm = _strip_accents_lower(text)
    tokens = re.findall(r"[a-z0-9]{3,}", norm)
    return {t for t in tokens if t not in _STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return (len(a & b) / union) if union else 0.0


def _types_compatible(a: RawListing | Listing, b: Listing) -> bool:
    if a.property_type == b.property_type:
        return True
    a_room = a.property_type == "room" or a.is_shared is True
    b_room = b.property_type == "room" or b.is_shared is True
    return a_room and b_room


def compute_match_score(
    item: RawListing | Listing,
    candidate: Listing,
) -> tuple[float, list[str]]:
    """Compute cross-platform duplicate similarity score in `[0.0, 0.98]` and reasons."""
    if not _types_compatible(item, candidate):
        return 0.0, []

    muni1 = _strip_accents_lower(item.municipality).strip()
    muni2 = _strip_accents_lower(candidate.municipality).strip()
    if muni1 and muni2 and muni1 != muni2:
        return 0.0, []

    p1 = float(item.price)
    p2 = float(candidate.price)
    min_p = min(p1, p2)
    if min_p <= 0 or (abs(p1 - p2) / min_p) > _MAX_PRICE_DIFF_RATIO:
        return 0.0, []

    dist_m: float | None = None
    if (
        item.latitude is not None
        and item.longitude is not None
        and candidate.latitude is not None
        and candidate.longitude is not None
    ):
        dist_m = haversine_distance_m(
            float(item.latitude),
            float(item.longitude),
            float(candidate.latitude),
            float(candidate.longitude),
        )
        if dist_m > _MAX_GEO_DISTANCE_M:
            return 0.0, []

    score = 0.0
    reasons: list[str] = []

    # 1. Street address matching
    core1, num1 = normalize_street_address(item.address)
    core2, num2 = normalize_street_address(candidate.address)
    if core1 and core2:
        if core1 == core2:
            if num1 and num2:
                if num1 == num2:
                    score += 0.55
                    reasons.append("street_exact")
                else:
                    score -= 0.35
            else:
                score += 0.35
                reasons.append("street_name")
        else:
            t1 = _tokenize_text(core1)
            t2 = _tokenize_text(core2)
            if _jaccard(t1, t2) >= 0.80:
                if num1 and num2 and num1 != num2:
                    score -= 0.35
                else:
                    score += 0.25
                    reasons.append("street_tokens")

    # 2. Geographic proximity
    if dist_m is not None:
        if dist_m <= 35.0:
            score += 0.45
            reasons.append("geo_<=35m")
        elif dist_m <= 80.0:
            score += 0.30
            reasons.append("geo_<=80m")
        elif dist_m <= 150.0:
            score += 0.15
            reasons.append("geo_<=150m")

    # 3. Surface area consistency
    if item.size_sqm is not None and candidate.size_sqm is not None:
        diff_sqm = abs(float(item.size_sqm) - float(candidate.size_sqm))
        if diff_sqm <= 2.0:
            score += 0.20
            reasons.append("size_exact")
        elif diff_sqm <= 4.0:
            score += 0.10
            reasons.append("size_close")
        elif diff_sqm > 10.0:
            score -= 0.25

    # 4. Rooms / roommates consistency
    is_room = item.property_type == "room" or candidate.property_type == "room"
    if is_room:
        if (
            item.max_roommates is not None
            and candidate.max_roommates is not None
            and item.max_roommates == candidate.max_roommates
        ):
            score += 0.10
            reasons.append("rooms_match")
    else:
        if (
            item.rooms is not None
            and candidate.rooms is not None
            and item.rooms == candidate.rooms
        ):
            score += 0.10
            reasons.append("rooms_match")

    # 5. Private bathroom consistency
    if (
        item.has_private_bathroom is not None
        and candidate.has_private_bathroom is not None
    ):
        if item.has_private_bathroom == candidate.has_private_bathroom:
            score += 0.05
            reasons.append("bath_match")
        else:
            score -= 0.10

    # 6. Availability date proximity
    if item.available_from is not None and candidate.available_from is not None:
        if abs((item.available_from - candidate.available_from).days) <= 3:
            score += 0.10
            reasons.append("avail_match")

    # 7. Title & description token similarity
    text1 = _tokenize_text(f"{item.title} {(item.description or '')[:400]}")
    text2 = _tokenize_text(f"{candidate.title} {(candidate.description or '')[:400]}")
    txt_sim = _jaccard(text1, text2)
    if txt_sim >= 0.55:
        score += 0.25
        reasons.append("text_high")
    elif txt_sim >= 0.35:
        score += 0.15
        reasons.append("text_mid")

    zone1 = _strip_accents_lower(item.zone).strip()
    zone2 = _strip_accents_lower(candidate.zone).strip()
    strong_anchors = {"street_exact", "street_name", "geo_<=35m", "geo_<=80m"}
    has_anchor = bool(set(reasons) & strong_anchors) or (
        "text_high" in reasons and bool(zone1 and zone1 == zone2)
    )
    if not has_anchor or score < MIN_DUPLICATE_SCORE:
        return 0.0, []

    return min(0.98, round(score, 3)), reasons


def find_duplicate_listing(
    session: Session,
    raw: RawListing,
) -> tuple[Listing, float, str] | None:
    """Find the best matching active cross-platform `Listing` for `raw`, if any."""
    candidates = (
        session.scalars(
            select(Listing)
            .where(
                Listing.is_active.is_(True),
                Listing.source != raw.source,
            )
            .options(selectinload(Listing.source_offers))
        )
        .unique()
        .all()
    )

    best_match: Listing | None = None
    best_score = 0.0
    best_reason = ""

    for cand in candidates:
        # Never merge two distinct listings that already come from the same platform.
        if any(offer.source == raw.source for offer in cand.source_offers):
            continue

        score, reasons = compute_match_score(raw, cand)
        if score >= MIN_DUPLICATE_SCORE and score > best_score:
            best_score = score
            best_match = cand
            best_reason = "+".join(reasons[:4])

    if best_match is None:
        return None
    return best_match, best_score, best_reason


def backfill_source_offers(session: Session) -> int:
    """Ensure every existing `Listing` has at least one `ListingSourceOffer` row."""
    listings = (
        session.scalars(select(Listing).options(selectinload(Listing.source_offers)))
        .unique()
        .all()
    )
    existing_keys: set[tuple[str, str]] = {
        (row.source, row.external_id)
        for row in session.scalars(select(ListingSourceOffer)).all()
    }

    created = 0
    for item in listings:
        if item.source_offers:
            continue
        key = (item.source, item.external_id)
        if key in existing_keys:
            continue
        existing_keys.add(key)
        session.add(
            ListingSourceOffer(
                listing_id=item.id,
                source=item.source,
                external_id=item.external_id,
                url=item.url,
                title=item.title,
                price=item.price,
                available_from=item.available_from,
                is_active=item.is_active,
                match_confidence=1.0,
                match_reason="initial_backfill",
                first_seen_at=item.first_seen_at,
                last_seen_at=item.last_seen_at,
            )
        )
        created += 1

    if created:
        session.flush()
        session.expire_all()
    return created


def _refresh_canonical_from_offers(
    session: Session,
    listing: Listing,
    now: datetime | None = None,
) -> None:
    """Sync canonical `Listing.price`, `source`, and `url` to the cheapest active offer."""
    offers = list(
        session.scalars(
            select(ListingSourceOffer).where(ListingSourceOffer.listing_id == listing.id)
        ).all()
    )
    if not offers:
        return

    active_offers = [o for o in offers if o.is_active]
    pool = active_offers if active_offers else offers
    best = min(pool, key=lambda o: (o.price, o.first_seen_at, o.id))

    old_price = listing.price
    listing.price = best.price
    listing.price_per_sqm = (
        round(best.price / listing.size_sqm, 2)
        if listing.size_sqm is not None and listing.size_sqm > 0
        else None
    )
    listing.source = best.source
    listing.external_id = best.external_id
    listing.url = best.url
    listing.is_active = bool(active_offers)

    if abs(best.price - old_price) > 1e-6:
        session.add(
            PriceHistory(
                listing_id=listing.id,
                price=best.price,
                price_per_sqm=listing.price_per_sqm,
                recorded_at=now or utcnow(),
            )
        )


def merge_duplicate_listings(session: Session) -> dict[str, int]:
    """Backfill missing offers and retroactively merge cross-platform duplicate listings."""
    backfilled = backfill_source_offers(session)

    active_listings = (
        session.scalars(
            select(Listing)
            .where(Listing.is_active.is_(True))
            .execution_options(populate_existing=True)
            .options(
                selectinload(Listing.source_offers),
                selectinload(Listing.price_history),
            )
            .order_by(Listing.first_seen_at.asc(), Listing.id.asc())
        )
        .unique()
        .all()
    )

    merged = 0
    removed_ids: set[int] = set()
    now = utcnow()

    for i, canonical in enumerate(active_listings):
        if canonical.id in removed_ids:
            continue

        canonical_sources = {o.source for o in canonical.source_offers} or {
            canonical.source
        }

        for cand in active_listings[i + 1 :]:
            if cand.id in removed_ids:
                continue
            cand_sources = {o.source for o in cand.source_offers} or {cand.source}
            if canonical_sources & cand_sources:
                continue

            score, reasons = compute_match_score(cand, canonical)
            if score < MIN_DUPLICATE_SCORE:
                continue

            reason_str = "+".join(reasons[:4])

            # Move source offers without triggering orphan deletion on `cand`
            existing_offer_keys = {
                (o.source, o.external_id) for o in canonical.source_offers
            }
            for offer in list(cand.source_offers):
                key = (offer.source, offer.external_id)
                if key in existing_offer_keys:
                    continue
                offer.listing = canonical
                offer.match_confidence = score
                offer.match_reason = reason_str
                existing_offer_keys.add(key)
                canonical_sources.add(offer.source)

            # Merge missing metadata into canonical
            if not canonical.address and cand.address:
                canonical.address = cand.address
            if canonical.latitude is None and cand.latitude is not None:
                canonical.latitude = cand.latitude
            if canonical.longitude is None and cand.longitude is not None:
                canonical.longitude = cand.longitude
            if canonical.size_sqm is None and cand.size_sqm is not None:
                canonical.size_sqm = cand.size_sqm
            if canonical.rooms is None and cand.rooms is not None:
                canonical.rooms = cand.rooms
            if canonical.bathrooms is None and cand.bathrooms is not None:
                canonical.bathrooms = cand.bathrooms
            if canonical.available_from is None and cand.available_from is not None:
                canonical.available_from = cand.available_from

            # Preserve user bookmarks without breaking unique constraint
            bookmarks = list(
                session.scalars(
                    select(UserSavedListing).where(UserSavedListing.listing_id == cand.id)
                ).all()
            )
            for bm in bookmarks:
                conflict = session.scalar(
                    select(UserSavedListing).where(
                        UserSavedListing.user_id == bm.user_id,
                        UserSavedListing.listing_id == canonical.id,
                        UserSavedListing.list_type == bm.list_type,
                    )
                )
                if conflict is None:
                    bm.listing_id = canonical.id
                else:
                    session.delete(bm)

            # Move price history rows cleanly via relationship reassignment
            for ph in list(cand.price_history):
                ph.listing = canonical

            session.flush()
            session.expire(cand)
            session.delete(cand)
            removed_ids.add(cand.id)
            _refresh_canonical_from_offers(session, canonical, now=now)
            session.expire(canonical, ["source_offers", "price_history"])
            merged += 1

    session.flush()

    multi_platform_listings = (
        session.scalar(
            select(func.count())
            .select_from(
                select(ListingSourceOffer.listing_id)
                .where(ListingSourceOffer.is_active.is_(True))
                .group_by(ListingSourceOffer.listing_id)
                .having(func.count(func.distinct(ListingSourceOffer.source)) >= 2)
                .subquery()
            )
        )
        or 0
    )

    return {
        "backfilled": backfilled,
        "merged": merged,
        "multi_platform_listings": int(multi_platform_listings),
    }

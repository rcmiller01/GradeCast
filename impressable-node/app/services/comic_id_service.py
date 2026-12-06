"""
Comic ID Service — exact-match disambiguation and ranking.

Two-stage pipeline:
  Stage 1 (always): catalog search + title/issue normalization + static scoring
  Stage A (optional): Gemini image metadata extraction (year range, publisher, format)
  Stage B (optional): Cloud Vision Web Detection escalation

Feature flags via environment vars:
  ENABLE_GEMINI_METADATA=true|false   (default: false)
  ENABLE_WEB_DETECTION=true|false     (default: false)
  ESCALATION_CANDIDATE_THRESHOLD=15   (default)
  ESCALATION_CONFIDENCE_THRESHOLD=0.65 (default)

Caching:
  Redis (optional, key: comic_id_resolve:<sha256>[:32], TTL: COMIC_ID_CACHE_TTL seconds)
  Falls back to no-cache when Redis is unavailable.
"""

import hashlib
import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Feature flags
# ---------------------------------------------------------------------------

ENABLE_GEMINI_METADATA: bool = os.getenv("ENABLE_GEMINI_METADATA", "false").lower() == "true"
ENABLE_WEB_DETECTION: bool = os.getenv("ENABLE_WEB_DETECTION", "false").lower() == "true"
ESCALATION_CANDIDATE_THRESHOLD: int = int(os.getenv("ESCALATION_CANDIDATE_THRESHOLD", "15"))
ESCALATION_CONFIDENCE_THRESHOLD: float = float(os.getenv("ESCALATION_CONFIDENCE_THRESHOLD", "0.65"))

# ---------------------------------------------------------------------------
# Redis cache (optional)
# ---------------------------------------------------------------------------

_redis_client = None


def _get_redis():
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    try:
        import redis  # type: ignore

        url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        c = redis.from_url(url, decode_responses=True, socket_timeout=1.0)
        c.ping()
        _redis_client = c
        return _redis_client
    except Exception:
        _redis_client = None  # disable for this session
        return None


_CACHE_TTL: int = int(os.getenv("COMIC_ID_CACHE_TTL", str(3 * 24 * 3600)))  # 3 days


def _cache_get(key: str) -> Optional[str]:
    r = _get_redis()
    if r:
        try:
            return r.get(key)
        except Exception:
            pass
    return None


def _cache_set(key: str, value: str) -> None:
    r = _get_redis()
    if r:
        try:
            r.setex(key, _CACHE_TTL, value)
        except Exception:
            pass


def _make_cache_key(
    title_norm: str,
    issue_norm: str,
    publisher: Optional[str],
    image_hash: Optional[str],
    flags: str,
) -> str:
    raw = f"{title_norm}|{issue_norm}|{publisher or ''}|{image_hash or ''}|{flags}"
    return "comic_id_resolve:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class CandidateItem:
    comic_catalog_id: str  # "gcd:{id}"
    series_name: str
    issue_number: str
    publisher: str
    series_start_year: Optional[int]
    volume: Optional[str]
    cover_date: Optional[str]
    format: str  # regular|annual|facsimile|reprint|special
    variant: Optional[str]
    confidence: float
    why: List[str] = field(default_factory=list)


@dataclass
class CandidateGroup:
    group_key: str
    series_start_year: Optional[int]
    volume: Optional[str]
    items: List[CandidateItem] = field(default_factory=list)


@dataclass
class EscalationInfo:
    triggered: bool
    reason: str
    providers_used: List[str]


@dataclass
class ResolveResponse:
    query_norm: Dict[str, Any]
    candidate_count: int
    groups: List[CandidateGroup]
    escalation: EscalationInfo


@dataclass
class TypeaheadSuggestion:
    series_name: str
    series_start_year: Optional[int]
    publisher: str
    normalized: str


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

# Strip everything that isn't word chars, whitespace, hyphen, or apostrophe
_PUNCT_RE = re.compile(r"[^\w\s'\-]", re.UNICODE)
_MULTI_WS_RE = re.compile(r"\s+")

# Words that disambiguate to non-regular format
_FORMAT_HINTS: Dict[str, str] = {
    "annual": "annual",
    "king size": "special",
    "king-size": "special",
    "giant size": "special",
    "giant-size": "special",
    "giants": "special",
    "special": "special",
    "facsimile": "facsimile",
    "reprint": "reprint",
    "replica": "reprint",
}


def normalize_title(title: str) -> str:
    """
    Normalize to lowercase, strip diacritics, collapse whitespace.
    Preserves hyphens and apostrophes (e.g. "Spider-Man", "Hawkeye's").
    """
    if not title:
        return ""
    t = title.lower()
    # NFKD decomposition → drop combining characters
    t = unicodedata.normalize("NFKD", t)
    t = t.encode("ascii", errors="ignore").decode()
    t = _PUNCT_RE.sub(" ", t)
    t = _MULTI_WS_RE.sub(" ", t).strip()
    return t


def detect_format(
    series_name: str,
    issue_number: str,
    variant_name: Optional[str] = None,
) -> str:
    """Infer issue format from series name / variant label."""
    combined = f"{series_name} {issue_number or ''} {variant_name or ''}".lower()
    for hint, fmt in _FORMAT_HINTS.items():
        if hint in combined:
            return fmt
    return "regular"


_ISSUE_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")


def parse_issue_number(raw: str) -> Tuple[Optional[float], str]:
    """
    Returns (numeric_value, display_str).
    numeric_value is None for non-numeric labels like "½", "A", "nn".
    """
    if not raw:
        return None, ""
    m = _ISSUE_NUM_RE.search(raw.strip())
    if m:
        return float(m.group(1)), raw.strip()
    return None, raw.strip()


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

_PUBLISHER_ALIASES: Dict[str, List[str]] = {
    "marvel": ["marvel", "marvel comics", "timely", "atlas"],
    "dc": ["dc comics", "dc", "detective comics", "national comics", "national periodical"],
    "image": ["image", "image comics"],
    "dark horse": ["dark horse", "dark horse comics"],
    "idw": ["idw", "idw publishing"],
    "archie": ["archie", "archie comics"],
    "charlton": ["charlton", "charlton comics"],
}


def _publisher_match(q_pub: Optional[str], candidate_pub: str) -> float:
    """Return confidence delta: +0.15 match, +0.10 partial, -0.10 explicit mismatch."""
    if not q_pub:
        return 0.0
    q_lower = q_pub.lower()
    c_lower = candidate_pub.lower()
    for _canonical, aliases in _PUBLISHER_ALIASES.items():
        q_is = any(a in q_lower for a in aliases)
        c_is = any(a in c_lower for a in aliases)
        if q_is and c_is:
            return 0.15
        if q_is ^ c_is:  # one matches, other doesn't → likely different publisher
            return -0.10
    if q_lower in c_lower or c_lower in q_lower:
        return 0.10
    return 0.0


def _title_similarity(a: str, b: str) -> float:
    """Token-overlap Jaccard similarity."""
    if a == b:
        return 1.0
    tokens_a = set(a.split())
    tokens_b = set(b.split())
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / max(len(tokens_a), len(tokens_b))


def score_candidate(
    raw: Dict[str, Any],
    query_title_norm: str,
    query_issue_display: str,
    query_issue_numeric: Optional[float],
    query_publisher: Optional[str],
) -> Tuple[float, List[str]]:
    """
    Compute confidence score [0, 1] and list of rationale strings.

    Score breakdown:
      title similarity:   0 – 0.50
      issue match:       +0.40 exact numeric / +0.35 string / -0.20 wrong
      publisher match:   ±0.15 / ±0.10
      format penalty:    -0.10 (non-regular when not requested)
      GCD trgm bonus:    0 – 0.05
    """
    series_norm = normalize_title(raw.get("series_name", ""))
    candidate_issue = (raw.get("issue_number") or raw.get("number") or "").strip()
    candidate_pub = raw.get("publisher") or raw.get("publisher_name") or ""
    candidate_fmt = detect_format(
        raw.get("series_name", ""),
        candidate_issue,
        raw.get("variant_name"),
    )
    why: List[str] = []

    # ── Title similarity (0 – 0.50) ────────────────────────────────────────
    title_sim = _title_similarity(query_title_norm, series_norm)
    score = title_sim * 0.50
    if title_sim >= 0.99:
        why.append("exact title match")
    elif title_sim >= 0.75:
        why.append(f"close title match ({title_sim:.0%})")
    elif title_sim < 0.40:
        why.append(f"low title similarity ({title_sim:.0%})")

    # ── Issue number (0, ±0.40) ─────────────────────────────────────────────
    if query_issue_display:
        cand_num, _ = parse_issue_number(candidate_issue)
        if query_issue_numeric is not None and cand_num is not None:
            if abs(query_issue_numeric - cand_num) < 0.001:
                score += 0.40
                why.append("exact issue number match")
            else:
                score -= 0.20
        elif query_issue_display.lower() == candidate_issue.lower():
            score += 0.35
            why.append("exact issue string match")
        else:
            score -= 0.15

    # ── Publisher (±0.10 – ±0.15) ──────────────────────────────────────────
    pub_delta = _publisher_match(query_publisher, candidate_pub)
    score += pub_delta
    if pub_delta > 0.0:
        why.append("publisher matched")
    elif pub_delta < 0.0:
        why.append("publisher mismatch (penalized)")

    # ── Format penalty (-0.10) ─────────────────────────────────────────────
    if candidate_fmt != "regular":
        score -= 0.10
        why.append(f"format={candidate_fmt} (penalized unless requested)")

    # ── GCD trigram similarity bonus (0 – 0.05) ────────────────────────────
    name_sim = float(raw.get("name_similarity") or 0.0)
    score += name_sim * 0.05

    return max(0.0, min(1.0, score)), why


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def group_candidates(items: List[CandidateItem]) -> List[CandidateGroup]:
    """
    Group by (series_name, series_start_year[, volume]).
    Groups sorted: known year newest-first, then unknown-year at end.
    Items within each group sorted confidence descending.
    """
    groups: Dict[str, CandidateGroup] = {}
    for item in items:
        year_part = str(item.series_start_year) if item.series_start_year else "Unknown"
        vol_part = f" Vol. {item.volume}" if item.volume else ""
        key = f"{item.series_name} ({year_part}){vol_part}"
        if key not in groups:
            groups[key] = CandidateGroup(
                group_key=key,
                series_start_year=item.series_start_year,
                volume=item.volume,
            )
        groups[key].items.append(item)

    result = sorted(
        groups.values(),
        key=lambda g: (0 if g.series_start_year else 1, -(g.series_start_year or 0)),
    )
    for g in result:
        g.items.sort(key=lambda i: i.confidence, reverse=True)
    return result


# ---------------------------------------------------------------------------
# Candidate fetch from GCD (+ future sources)
# ---------------------------------------------------------------------------


def _gcd_row_to_candidate(
    raw: Dict[str, Any],
    query_title_norm: str,
    query_issue_display: str,
    query_issue_numeric: Optional[float],
    query_publisher: Optional[str],
) -> CandidateItem:
    score, why = score_candidate(
        raw,
        query_title_norm,
        query_issue_display,
        query_issue_numeric,
        query_publisher,
    )
    year_began = (
        raw.get("year_began")
        or raw.get("year")
        or raw.get("series_year_began")
    )
    cover_date = raw.get("publication_date") or raw.get("key_date")
    issue_display = (raw.get("issue_number") or raw.get("number") or "").strip()
    pub = raw.get("publisher") or raw.get("publisher_name") or "Unknown"
    fmt = detect_format(
        raw.get("series_name", ""),
        issue_display,
        raw.get("variant_name"),
    )
    # coerce year to int
    if year_began is not None:
        try:
            year_began = int(str(year_began)[:4])
        except (ValueError, TypeError):
            year_began = None

    return CandidateItem(
        comic_catalog_id=f"gcd:{raw.get('gcd_issue_id') or raw.get('id', '')}",
        series_name=raw.get("series_name", ""),
        issue_number=issue_display,
        publisher=pub,
        series_start_year=year_began,
        volume=str(raw["volume"]) if raw.get("volume") else None,
        cover_date=str(cover_date)[:10] if cover_date else None,
        format=fmt,
        variant=raw.get("variant_name") or None,
        confidence=score,
        why=why,
    )


def fetch_candidates(
    title: str,
    issue_number: Optional[str],
    publisher: Optional[str] = None,
    limit: int = 60,
) -> List[CandidateItem]:
    """
    Fetch ranked candidates from catalog sources (GCD first, extensible).
    Returns list sorted by confidence descending, deduplicated by comic_catalog_id.
    """
    from .gcd_local import get_gcd_service  # lazy import; GCD may not be available

    title_norm = normalize_title(title)
    issue_numeric, issue_display = parse_issue_number(issue_number or "")

    candidates: List[CandidateItem] = []

    try:
        gcd = get_gcd_service()
        if gcd.is_available():
            rows = gcd.search_issues(
                series_name=title_norm or title,
                issue_number=issue_display if issue_display else None,
                publisher=publisher,
                limit=limit,
            )
            for row in rows:
                candidates.append(
                    _gcd_row_to_candidate(
                        row, title_norm, issue_display, issue_numeric, publisher
                    )
                )
    except Exception as e:
        logger.warning(f"GCD candidate fetch failed: {e}")

    # Deduplicate by comic_catalog_id
    seen: set = set()
    deduped: List[CandidateItem] = []
    for c in candidates:
        if c.comic_catalog_id not in seen:
            seen.add(c.comic_catalog_id)
            deduped.append(c)

    deduped.sort(key=lambda c: c.confidence, reverse=True)
    return deduped


# ---------------------------------------------------------------------------
# Typeahead
# ---------------------------------------------------------------------------


def fetch_typeahead_suggestions(
    query: str, limit: int = 8
) -> List[TypeaheadSuggestion]:
    """
    Return series-level suggestions for autocomplete.
    Does NOT require issue number — returns unique series names with start year.
    """
    if len(query.strip()) < 2:
        return []

    norm = normalize_title(query)

    from .gcd_local import get_gcd_service

    try:
        gcd = get_gcd_service()
        if not gcd.is_available():
            return []
        rows = gcd.search_series(series_name=norm or query, limit=limit * 4)
    except Exception as e:
        logger.warning(f"Typeahead GCD series query failed: {e}")
        return []

    seen: set = set()
    suggestions: List[TypeaheadSuggestion] = []
    for row in rows:
        sname = row.get("series_name") or row.get("name") or ""
        year = row.get("year_began")
        pub = row.get("publisher") or row.get("publisher_name") or "Unknown"
        sname_norm = normalize_title(sname)
        # Key on normalized name + year to deduplicate same series/same year from different publishers rarely
        key = f"{sname_norm}|{year}"
        if key not in seen:
            seen.add(key)
            suggestions.append(
                TypeaheadSuggestion(
                    series_name=sname,
                    series_start_year=int(year) if year else None,
                    publisher=pub,
                    normalized=sname_norm,
                )
            )
        if len(suggestions) >= limit:
            break
    return suggestions


# ---------------------------------------------------------------------------
# Gemini / Web Detection signal application
# ---------------------------------------------------------------------------


def _apply_gemini_signals(
    candidates: List[CandidateItem], signals: Dict[str, Any]
) -> List[CandidateItem]:
    """Adjust candidate confidence scores using Gemini-extracted metadata."""
    if not signals:
        return candidates

    year_range = signals.get("likely_series_start_year_range")  # [low, high] or None
    inferred_publisher = (signals.get("inferred_publisher") or "").lower()
    pub_confidence = float(signals.get("publisher_confidence") or 0.5)
    inferred_format = signals.get("inferred_format")

    for c in candidates:
        delta = 0.0

        if year_range and c.series_start_year:
            low, high = int(year_range[0]), int(year_range[1])
            if low <= c.series_start_year <= high:
                delta += 0.15
                c.why.append(f"gemini year range {low}–{high} matched")
            elif abs(c.series_start_year - (low + high) / 2) <= 5:
                delta += 0.05

        if inferred_publisher and pub_confidence >= 0.6:
            pub_lower = c.publisher.lower()
            if inferred_publisher in pub_lower or pub_lower in inferred_publisher:
                delta += 0.10
                c.why.append("gemini publisher matched")

        if inferred_format and inferred_format != "regular":
            if c.format == inferred_format:
                delta += 0.08
                c.why.append(f"gemini format={inferred_format} confirmed")
            elif c.format == "regular":
                delta -= 0.05

        c.confidence = max(0.0, min(1.0, c.confidence + delta))

    candidates.sort(key=lambda c: c.confidence, reverse=True)
    return candidates


def _apply_web_entities(
    candidates: List[CandidateItem], entities: List[str]
) -> List[CandidateItem]:
    """Adjust candidate confidence scores using Cloud Vision web entities."""
    if not entities:
        return candidates

    entities_lower = [normalize_title(e) for e in entities]

    for c in candidates:
        matched: List[str] = []
        year_str = str(c.series_start_year) if c.series_start_year else ""
        series_norm = normalize_title(c.series_name)

        for ent_norm in entities_lower:
            if series_norm in ent_norm or ent_norm in series_norm:
                matched.append(ent_norm)
            elif year_str and year_str in ent_norm:
                matched.append(f"year:{year_str}")

        if matched:
            delta = min(0.20, 0.07 * len(set(matched)))
            c.confidence = min(1.0, c.confidence + delta)
            c.why.append(f"web entity matched: {matched[0]}")

    candidates.sort(key=lambda c: c.confidence, reverse=True)
    return candidates


# ---------------------------------------------------------------------------
# Main resolve entry point
# ---------------------------------------------------------------------------


def resolve_comic(
    title: str,
    issue_number: str,
    publisher: Optional[str] = None,
    image_s3_key: Optional[str] = None,
    use_image_match: bool = False,
    image_sha256: Optional[str] = None,
) -> ResolveResponse:
    """
    Full resolution pipeline with optional Gemini and Web Detection enrichment.
    Results are cached in Redis (skip cache when image_s3_key present for freshness).
    """
    title_norm = normalize_title(title)
    issue_numeric, issue_display = parse_issue_number(issue_number)
    pub_norm = normalize_title(publisher) if publisher else None
    flags = (
        f"gemini={ENABLE_GEMINI_METADATA}"
        f",web={ENABLE_WEB_DETECTION}"
        f",img={use_image_match}"
    )

    cache_key = _make_cache_key(title_norm, issue_display, pub_norm, image_sha256, flags)

    # Try cache (only when no image — image path produces fresh results)
    if not image_s3_key:
        cached = _cache_get(cache_key)
        if cached:
            try:
                return _dict_to_resolve_response(json.loads(cached))
            except Exception:
                pass

    query_norm = {
        "title_norm": title_norm,
        "issue_number": issue_display,
        "issue_numeric": issue_numeric,
        "publisher": pub_norm,
    }

    # ── Stage 1: catalog fetch ───────────────────────────────────────────────
    candidates = fetch_candidates(
        title, issue_display or issue_number, publisher, limit=60
    )
    providers_used = ["catalog_only"]

    # ── Stage A: Gemini ──────────────────────────────────────────────────────
    if ENABLE_GEMINI_METADATA and image_s3_key:
        try:
            from .metadata_providers import get_gemini_extractor

            extractor = get_gemini_extractor()
            if extractor.is_available():
                signals = extractor.extract(
                    image_s3_key, f"{title} #{issue_number}"
                )
                candidates = _apply_gemini_signals(candidates, signals)
                providers_used.append("gemini")
        except Exception as e:
            logger.warning(f"Gemini metadata extraction failed: {e}")

    # ── Escalation decision ─────────────────────────────────────────────────
    top_confidence = max((c.confidence for c in candidates), default=0.0)
    escalation_triggered = (
        len(candidates) > ESCALATION_CANDIDATE_THRESHOLD
        or top_confidence < ESCALATION_CONFIDENCE_THRESHOLD
        or use_image_match
    )
    if len(candidates) > ESCALATION_CANDIDATE_THRESHOLD:
        escalation_reason = f"candidate_count>{ESCALATION_CANDIDATE_THRESHOLD}"
    elif top_confidence < ESCALATION_CONFIDENCE_THRESHOLD:
        escalation_reason = "low_confidence"
    elif use_image_match:
        escalation_reason = "user_requested"
    else:
        escalation_reason = ""

    # ── Stage B: Web Detection ───────────────────────────────────────────────
    if escalation_triggered and ENABLE_WEB_DETECTION and image_s3_key:
        try:
            from .metadata_providers import get_web_detector

            detector = get_web_detector()
            if detector.is_available():
                entities = detector.detect(image_s3_key)
                candidates = _apply_web_entities(candidates, entities)
                providers_used.append("web_detection")
        except Exception as e:
            logger.warning(f"Web Detection escalation failed: {e}")

    groups = group_candidates(candidates)
    response = ResolveResponse(
        query_norm=query_norm,
        candidate_count=len(candidates),
        groups=groups,
        escalation=EscalationInfo(
            triggered=escalation_triggered,
            reason=escalation_reason,
            providers_used=providers_used,
        ),
    )

    # Cache (no image path → stable result)
    if not image_s3_key:
        try:
            _cache_set(cache_key, json.dumps(_resolve_response_to_dict(response)))
        except Exception:
            pass

    return response


# ---------------------------------------------------------------------------
# Serialization helpers (for cache + HTTP response)
# ---------------------------------------------------------------------------


def _resolve_response_to_dict(r: ResolveResponse) -> Dict[str, Any]:
    return {
        "query_norm": r.query_norm,
        "candidate_count": r.candidate_count,
        "groups": [
            {
                "group_key": g.group_key,
                "series_start_year": g.series_start_year,
                "volume": g.volume,
                "items": [
                    {
                        "comic_catalog_id": i.comic_catalog_id,
                        "series_name": i.series_name,
                        "issue_number": i.issue_number,
                        "publisher": i.publisher,
                        "series_start_year": i.series_start_year,
                        "volume": i.volume,
                        "format": i.format,
                        "variant": i.variant,
                        "cover_date": i.cover_date,
                        "confidence": round(i.confidence, 4),
                        "why": i.why,
                    }
                    for i in g.items
                ],
            }
            for g in r.groups
        ],
        "escalation": {
            "triggered": r.escalation.triggered,
            "reason": r.escalation.reason,
            "providers_used": r.escalation.providers_used,
        },
    }


def _dict_to_resolve_response(d: Dict[str, Any]) -> ResolveResponse:
    groups = [
        CandidateGroup(
            group_key=g["group_key"],
            series_start_year=g.get("series_start_year"),
            volume=g.get("volume"),
            items=[
                CandidateItem(
                    comic_catalog_id=i["comic_catalog_id"],
                    series_name=i["series_name"],
                    issue_number=i["issue_number"],
                    publisher=i["publisher"],
                    series_start_year=i.get("series_start_year"),
                    volume=i.get("volume"),
                    cover_date=i.get("cover_date"),
                    format=i.get("format", "regular"),
                    variant=i.get("variant"),
                    confidence=i.get("confidence", 0.0),
                    why=i.get("why", []),
                )
                for i in g.get("items", [])
            ],
        )
        for g in d.get("groups", [])
    ]
    return ResolveResponse(
        query_norm=d.get("query_norm", {}),
        candidate_count=d.get("candidate_count", 0),
        groups=groups,
        escalation=EscalationInfo(
            triggered=d["escalation"]["triggered"],
            reason=d["escalation"]["reason"],
            providers_used=d["escalation"]["providers_used"],
        ),
    )

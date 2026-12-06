"""Clean-reference catalog backed by local GCD metadata.

The GCD source tables remain read-only. This module optionally creates an
app-owned ``cg_reference_candidates`` table in the same PostgreSQL instance for
local development so CoverBrowser variants can be cached and audited against
GCD issue metadata before they are used as clean references.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
import psycopg2
from psycopg2.extras import RealDictCursor

from app.services.reference_fetch_policy import external_reference_fetch_enabled

logger = logging.getLogger(__name__)

COVERBROWSER_BASE = "https://www.coverbrowser.com/image"

# ---------------------------------------------------------------------------
# Local reference-image store (WO-2026-07-09-D3)
#
# Fetched reference candidate images are retained on local disk alongside
# other app-retained images (see PremiumPipelineService's UPLOAD_DIR
# pattern), keyed by (gcd_issue_id, side). This makes the local copy the
# fast path for "have we already fetched this reference" regardless of
# whether the GCD/Postgres DB (cg_reference_candidates) is reachable — the
# DB write in upsert_candidate remains best-effort/guarded on top.
#
# Durability: the in-memory index is backed by a write-through sidecar JSON
# file (index.json) in the store directory, updated atomically (temp file +
# os.replace) on every store. A process restart with the DB down lazy-loads
# the sidecar on the first read/store instead of refetching every
# reference. Index paths are stored relative to the store root so the store
# directory can be relocated wholesale.
#
# Variant keying (WO-2026-07-10-F): a single (gcd_issue_id, side) can have
# more than one legitimate reference image — CoverBrowser variant URLs may
# be different printings/promo variants of the same issue, and a copy that
# visually mismatches one submitted photo can be exactly right for another.
# Index keys are therefore "<gcd_issue_id>:<side>[:<variant>]" and files are
# named "<side>.jpg" (variant "1") or "<side>_<variant>.jpg" (other
# variants). Variant "1" intentionally keeps the pre-WO-F unsuffixed
# key/filename so existing single-variant stores and callers that never
# pass a variant remain byte-identical; every legacy sidecar entry (key
# with no ":<variant>" segment) is treated as variant "1" on read. Rejection
# of a variant for one session's photos is never recorded on the entry
# itself (see premium_pipeline._maybe_validate_clean_cover_identity) — only
# fetch/store failures (which simply never produce an entry) exclude a
# variant store-wide.
# ---------------------------------------------------------------------------

REFERENCE_CACHE_DIR = Path(os.getenv(
    "PREMIUM_REFERENCE_CACHE_DIR",
    str(Path(__file__).resolve().parents[2] / "data" / "premium_reference_cache"),
))

REFERENCE_INDEX_FILENAME = "index.json"

# In-memory (gcd_issue_id, side, variant) -> absolute local_path index,
# module-level so it survives across ReferenceCatalogService() instances
# within a process — same in-memory-store pattern as premium_pipeline.py's
# session dict. Hydrated lazily from the sidecar index file when cold.
_LOCAL_REFERENCE_INDEX: dict[tuple[int, str, str], str] = {}

# Store root the in-memory index was last hydrated from. None (fresh
# process) or a REFERENCE_CACHE_DIR change (e.g. tests) triggers a sidecar
# reload on the next read/store.
_SIDECAR_LOADED_ROOT: Optional[Path] = None

# cg_reference_candidates schema-creation / DB-availability warnings are
# process-wide, keyed by connection string, so a down/misconfigured DB logs
# once instead of once per lookup (WO-2026-07-10-F).
_SCHEMA_ENSURE_ATTEMPTED: set[str] = set()
_DB_UNAVAILABLE_WARNED: set[str] = set()

_REFERENCE_FETCH_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; GradeCast/1.0)",
    "Referer": "https://www.coverbrowser.com/",
}


def _sidecar_index_path() -> Path:
    return REFERENCE_CACHE_DIR / REFERENCE_INDEX_FILENAME


def _index_key(gcd_issue_id: int, side: str, variant: str = "1") -> str:
    """Sidecar/in-memory index key. Variant "1" keeps the pre-WO-F
    unsuffixed "<gcd_issue_id>:<side>" form (see the module docstring)."""
    if variant == "1":
        return f"{gcd_issue_id}:{side}"
    return f"{gcd_issue_id}:{side}:{variant}"


def _parse_index_key(key_str: str) -> Optional[tuple[int, str, str]]:
    """Parse a sidecar key into (gcd_issue_id, side, variant).

    Two-part legacy keys ("<id>:<side>", pre-WO-F) parse as variant "1".
    Returns None for anything that doesn't fit either shape.
    """
    parts = key_str.split(":", 2)
    if len(parts) == 2:
        issue_str, side = parts
        variant = "1"
    elif len(parts) == 3:
        issue_str, side, variant = parts
    else:
        return None
    if not issue_str.isdigit() or not side or not variant:
        return None
    return int(issue_str), side, variant


def _relativize_for_index(local_path: str) -> str:
    """Store paths relative to the store root when possible.

    Paths outside the store root (callers may register copies retained
    elsewhere) are kept absolute — still durable, just not relocatable with
    the store directory.
    """
    try:
        return str(Path(local_path).resolve().relative_to(REFERENCE_CACHE_DIR.resolve()))
    except (ValueError, OSError):
        return str(local_path)


def _absolutize_from_index(raw: str) -> str:
    path = Path(raw)
    if path.is_absolute():
        return str(path)
    return str(REFERENCE_CACHE_DIR / path)


def _read_raw_sidecar() -> dict[str, dict[str, Any]]:
    """Read the sidecar index JSON.

    A missing file is the normal fresh-store case (empty index, debug log
    only). A corrupt file degrades to a rebuild-by-scan of the store
    directory — the on-disk layout (<gcd_issue_id>/<side>.jpg) is
    deterministic enough to recover the key -> path mapping, losing only
    the source_url/stored_at provenance for the rebuilt entries.
    """
    index_path = _sidecar_index_path()
    if not index_path.exists():
        logger.debug("Reference sidecar index not found at %s (fresh store)", index_path)
        return {}
    try:
        data = json.loads(index_path.read_text())
        if not isinstance(data, dict):
            raise ValueError(f"expected JSON object, got {type(data).__name__}")
        return {
            str(key): dict(value)
            for key, value in data.items()
            if isinstance(value, dict) and value.get("path")
        }
    except Exception as exc:
        logger.warning(
            "Reference sidecar index corrupt at %s (%s); rebuilding from store scan",
            index_path, exc,
        )
        return _rebuild_sidecar_from_scan()


def _rebuild_sidecar_from_scan() -> dict[str, dict[str, Any]]:
    """Recover index entries by scanning the deterministic store layout.

    Filenames are "<side>.jpg" (variant "1") or "<side>_<variant>.jpg"
    (other variants) — side values ("front"/"back") never contain an
    underscore, so splitting the stem on the first "_" recovers both parts
    unambiguously.
    """
    entries: dict[str, dict[str, Any]] = {}
    root = REFERENCE_CACHE_DIR
    try:
        if not root.is_dir():
            return entries
        for issue_dir in root.iterdir():
            if not issue_dir.is_dir() or not issue_dir.name.isdigit():
                continue
            for image_path in issue_dir.glob("*.jpg"):
                side, sep, variant = image_path.stem.partition("_")
                if not sep:
                    variant = "1"
                key = _index_key(int(issue_dir.name), side, variant)
                entries[key] = {
                    "path": f"{issue_dir.name}/{image_path.name}",
                    "source_url": "",
                    "stored_at": datetime.fromtimestamp(
                        image_path.stat().st_mtime, tz=timezone.utc
                    ).isoformat(),
                }
    except Exception as exc:
        logger.warning("Reference store scan failed: %s", exc)
        return {}
    if entries:
        _write_raw_sidecar(entries)
    return entries


def _write_raw_sidecar(entries: dict[str, dict[str, Any]]) -> None:
    """Atomically persist the sidecar index (temp file + os.replace)."""
    index_path = _sidecar_index_path()
    tmp_path = index_path.with_name(f"{REFERENCE_INDEX_FILENAME}.tmp")
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(json.dumps(entries, indent=2, sort_keys=True))
        os.replace(tmp_path, index_path)
    except Exception as exc:
        logger.warning("Reference sidecar index write failed: %s", exc)
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _ensure_sidecar_loaded() -> None:
    """Hydrate the in-memory index from the sidecar when cold.

    "Cold" means this process hasn't loaded the current store root yet
    (fresh process, or REFERENCE_CACHE_DIR changed). In-memory entries win
    over sidecar entries — memory is at least as current within a process.
    """
    global _SIDECAR_LOADED_ROOT
    root = REFERENCE_CACHE_DIR
    if _SIDECAR_LOADED_ROOT == root:
        return
    for key_str, entry in _read_raw_sidecar().items():
        parsed = _parse_index_key(key_str)
        if parsed is None:
            continue
        gcd_issue_id, side, variant = parsed
        key = (gcd_issue_id, side, variant)
        if key not in _LOCAL_REFERENCE_INDEX:
            _LOCAL_REFERENCE_INDEX[key] = _absolutize_from_index(str(entry["path"]))
    _SIDECAR_LOADED_ROOT = root


@dataclass(frozen=True)
class GCDIdentityMatch:
    submitted_title: str
    submitted_issue: str
    submitted_publisher: str = ""
    submitted_year: int = 0
    verification_state: str = "unavailable"
    reason: str = ""
    gcd_issue_id: Optional[int] = None
    gcd_series_id: Optional[int] = None
    gcd_title: str = ""
    gcd_issue_number: str = ""
    gcd_publisher: str = ""
    gcd_year: Optional[int] = None
    name_similarity: float = 0.0

    @property
    def confirmed(self) -> bool:
        return self.verification_state == "gcd_confirmed"

    @property
    def canonical_title(self) -> str:
        return self.gcd_title or self.submitted_title

    @property
    def canonical_issue(self) -> str:
        return self.gcd_issue_number or self.submitted_issue


@dataclass(frozen=True)
class ReferenceCandidate:
    side: str
    provider: str
    source_url: str
    variant: str
    metadata_status: str
    metadata_score: float
    identity: GCDIdentityMatch
    local_path: str = ""
    match_quality: str = "untested"
    rejection_reason: str = ""


def _slugify(title: str) -> str:
    title = re.sub(r"\s*\(.*?\)\s*", " ", title or "")
    slug = title.lower().strip()
    slug = re.sub(r"[^a-z0-9\s-]", "", slug)
    slug = re.sub(r"\s+", "-", slug).strip("-")
    return slug


def _coverbrowser_slug_variants(title: str) -> list[str]:
    base = _slugify(title)
    if not base:
        return []
    variants = [base]
    variants.append(base[4:] if base.startswith("the-") else f"the-{base}")
    aliases = {
        "amazing-spider-man": ["amazing-spiderman"],
        "amazing-spiderman": ["amazing-spider-man"],
        "incredible-hulk": ["hulk"],
        "hulk": ["incredible-hulk"],
        "uncanny-x-men": ["x-men"],
        "captain-america": ["tales-of-suspense"],
        "iron-man": ["tales-of-suspense"],
        "thor": ["journey-into-mystery"],
    }
    variants.extend(aliases.get(base, []))
    out: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        if variant and variant not in seen:
            seen.add(variant)
            out.append(variant)
    return out


class ReferenceCatalogService:
    """Validate issue identity with GCD and catalog clean-reference variants."""

    def __init__(self, gcd_service: Any = None, connection_string: str | None = None):
        self._gcd = gcd_service
        self.connection_string = connection_string or self._connection_string_from_env()
        if not self.connection_string and gcd_service is not None:
            self.connection_string = getattr(gcd_service, "connection_string", None)

    @staticmethod
    def _connection_string_from_env() -> str | None:
        url = os.getenv("GCD_DATABASE_URL")
        if url:
            return url
        host = os.getenv("GCD_DB_HOST")
        if not host:
            return None
        port = os.getenv("GCD_DB_PORT", "5432")
        name = os.getenv("GCD_DB_NAME", "gcd")
        user = os.getenv("GCD_DB_USER", "postgres")
        password = os.getenv("GCD_DB_PASSWORD")
        auth = f"{user}:{password}" if password else user
        return f"postgresql://{auth}@{host}:{port}/{name}"

    def is_available(self) -> bool:
        if self._gcd is not None and hasattr(self._gcd, "is_available"):
            try:
                if self._gcd.is_available():
                    return True
            except Exception:
                pass
        if not self.connection_string:
            return False
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
            return True
        except Exception:
            return False

    def ensure_schema(self) -> None:
        """Create the app-owned cg_reference_candidates table if missing.

        WO-2026-07-10-F: guarded to attempt this at most once per process
        per connection string (idempotent — CREATE TABLE IF NOT EXISTS is
        already safe to repeat, this just avoids a DB round-trip on every
        lookup/store). A DB that's unreachable or otherwise fails schema
        creation is warned about once per process (see
        _warn_db_unavailable_once), not on every call site that would
        otherwise hit the same "relation does not exist" condition.
        """
        if not self.connection_string:
            return
        if self.connection_string in _SCHEMA_ENSURE_ATTEMPTED:
            return
        _SCHEMA_ENSURE_ATTEMPTED.add(self.connection_string)
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS cg_reference_candidates (
                            id BIGSERIAL PRIMARY KEY,
                            gcd_issue_id BIGINT,
                            gcd_series_id BIGINT,
                            side TEXT NOT NULL,
                            provider TEXT NOT NULL,
                            provider_variant TEXT NOT NULL DEFAULT '',
                            source_url TEXT NOT NULL,
                            local_path TEXT NOT NULL DEFAULT '',
                            metadata_status TEXT NOT NULL,
                            metadata_score DOUBLE PRECISION NOT NULL DEFAULT 0,
                            match_quality TEXT NOT NULL DEFAULT 'untested',
                            rejection_reason TEXT NOT NULL DEFAULT '',
                            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                            UNIQUE (side, provider, source_url)
                        )
                        """
                    )
            logger.debug("Reference catalog schema ready")
        except Exception as exc:
            self._warn_db_unavailable_once(exc)

    def _warn_db_unavailable_once(self, exc: Exception) -> None:
        key = self.connection_string or ""
        if key in _DB_UNAVAILABLE_WARNED:
            return
        _DB_UNAVAILABLE_WARNED.add(key)
        logger.warning("Reference catalog schema unavailable: %s", exc)

    def confirm_identity(
        self,
        *,
        title: str,
        issue_number: str,
        publisher: str = "",
        year: int = 0,
    ) -> GCDIdentityMatch:
        title = (title or "").strip()
        issue_number = (issue_number or "").strip()
        publisher = (publisher or "").strip()
        year = int(year or 0)
        if not title or not issue_number:
            return GCDIdentityMatch(
                submitted_title=title,
                submitted_issue=issue_number,
                submitted_publisher=publisher,
                submitted_year=year,
                verification_state="missing_metadata",
                reason="title_or_issue_missing",
            )

        rows = self._search_gcd(title, issue_number, publisher, year, limit=5)
        if not rows:
            return GCDIdentityMatch(
                submitted_title=title,
                submitted_issue=issue_number,
                submitted_publisher=publisher,
                submitted_year=year,
                verification_state="gcd_not_found",
                reason="no matching GCD issue",
            )

        best = rows[0]
        best_issue = str(best.get("issue_number", "") or "")
        try:
            similarity = float(best.get("name_similarity", 0.0) or 0.0)
        except (TypeError, ValueError):
            similarity = 0.0
        issue_matches = best_issue.lower() == issue_number.lower()
        state = "gcd_confirmed" if issue_matches and similarity >= 0.45 else "gcd_conflict"
        reason = "matched title and issue" if state == "gcd_confirmed" else "best GCD row did not strongly match"
        return GCDIdentityMatch(
            submitted_title=title,
            submitted_issue=issue_number,
            submitted_publisher=publisher,
            submitted_year=year,
            verification_state=state,
            reason=reason,
            gcd_issue_id=best.get("gcd_issue_id"),
            gcd_series_id=best.get("gcd_series_id"),
            gcd_title=str(best.get("series_name", "") or ""),
            gcd_issue_number=best_issue,
            gcd_publisher=str(best.get("publisher", "") or ""),
            gcd_year=best.get("year_on_sale"),
            name_similarity=similarity,
        )

    def _search_gcd(
        self,
        title: str,
        issue_number: str,
        publisher: str,
        year: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        if self._gcd is not None and hasattr(self._gcd, "search_issues"):
            return list(
                self._gcd.search_issues(
                    series_name=title,
                    issue_number=issue_number,
                    publisher=publisher or None,
                    year=year or None,
                    limit=limit,
                )
            )
        if not self.connection_string:
            return []
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT
                            i.id AS gcd_issue_id,
                            s.id AS gcd_series_id,
                            s.name AS series_name,
                            i.number AS issue_number,
                            CASE
                                WHEN i.key_date ~ '^\\d{4}' THEN SUBSTRING(i.key_date FROM 1 FOR 4)::int
                                WHEN i.on_sale_date ~ '^\\d{4}' THEN SUBSTRING(i.on_sale_date FROM 1 FOR 4)::int
                                ELSE s.year_began
                            END AS year_on_sale,
                            p.name AS publisher,
                            i.variant_name,
                            SIMILARITY(s.name, %s) AS name_similarity
                        FROM gcd_issue i
                        JOIN gcd_series s ON i.series_id = s.id
                        JOIN gcd_publisher p ON s.publisher_id = p.id
                        WHERE s.name %% %s
                          AND i.number = %s
                          AND (%s = '' OR p.name %% %s)
                          AND (
                            %s = 0
                            OR (i.key_date ~ '^\\d{4}' AND SUBSTRING(i.key_date FROM 1 FOR 4)::int = %s)
                            OR (i.on_sale_date ~ '^\\d{4}' AND SUBSTRING(i.on_sale_date FROM 1 FOR 4)::int = %s)
                            OR s.year_began = %s
                          )
                        ORDER BY name_similarity DESC, s.year_began DESC NULLS LAST
                        LIMIT %s
                        """,
                        (
                            title,
                            title,
                            issue_number,
                            publisher,
                            publisher,
                            year,
                            year,
                            year,
                            year,
                            limit,
                        ),
                    )
                    return [dict(row) for row in cur.fetchall()]
        except Exception as exc:
            logger.warning("GCD identity query failed: %s", exc)
            return []

    def build_coverbrowser_candidates(
        self,
        identity: GCDIdentityMatch,
        *,
        side: str = "front",
        max_variants: int = 3,
    ) -> list[ReferenceCandidate]:
        if side != "front":
            return []
        if not identity.confirmed:
            return []
        # WO-2026-07-10-F: variant is the candidate's position across the
        # whole flattened list (not just its variant_index within one
        # slug), so it's unique store-wide — multiple slugs can otherwise
        # both produce a "1", "2", "3" variant_index. Position 1 keeps the
        # bare "1" string, which is also the pre-WO-F sentinel used for the
        # unsuffixed "<side>.jpg" store layout (see _index_key), so the
        # common single-candidate-match case is unaffected on disk.
        out: list[ReferenceCandidate] = []
        for slug in _coverbrowser_slug_variants(identity.canonical_title):
            for variant_index in range(1, max_variants + 1):
                url = f"{COVERBROWSER_BASE}/{slug}/{identity.canonical_issue}-{variant_index}.jpg"
                out.append(
                    ReferenceCandidate(
                        side=side,
                        provider="coverbrowser",
                        source_url=url,
                        variant=str(len(out) + 1),
                        metadata_status=identity.verification_state,
                        metadata_score=identity.name_similarity,
                        identity=identity,
                    )
                )
        return out

    def upsert_candidate(self, candidate: ReferenceCandidate, local_path: str = "") -> None:
        if not self.connection_string:
            return
        self.ensure_schema()
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO cg_reference_candidates (
                            gcd_issue_id, gcd_series_id, side, provider,
                            provider_variant, source_url, local_path,
                            metadata_status, metadata_score, match_quality,
                            rejection_reason, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (side, provider, source_url) DO UPDATE SET
                            local_path = EXCLUDED.local_path,
                            metadata_status = EXCLUDED.metadata_status,
                            metadata_score = EXCLUDED.metadata_score,
                            match_quality = EXCLUDED.match_quality,
                            rejection_reason = EXCLUDED.rejection_reason,
                            updated_at = EXCLUDED.updated_at
                        """,
                        (
                            candidate.identity.gcd_issue_id,
                            candidate.identity.gcd_series_id,
                            candidate.side,
                            candidate.provider,
                            candidate.variant,
                            candidate.source_url,
                            local_path or candidate.local_path,
                            candidate.metadata_status,
                            candidate.metadata_score,
                            candidate.match_quality,
                            candidate.rejection_reason,
                            datetime.now(timezone.utc),
                        ),
                    )
        except Exception as exc:
            logger.warning("Reference candidate catalog write failed: %s", exc)

    # ------------------------------------------------------------------
    # Local reference-image store (WO-2026-07-09-D3)
    # ------------------------------------------------------------------

    def get_stored_reference(
        self, gcd_issue_id: Optional[int], side: str = "front", variant: str = "1"
    ) -> Optional[str]:
        """Return a previously stored local reference image path, if any.

        Checked first from the in-memory index (lazily hydrated from the
        durable sidecar index file, so a process restart with the DB down
        still finds stored copies), then — for the default variant "1"
        only — falls back to the cg_reference_candidates local_path column
        when a Postgres connection is configured (the DB fallback predates
        variant keying and isn't variant-filtered; see list_stored_variants
        for enumerating other variants). Entries whose file no longer
        exists on disk are treated as absent. Returns None (and never
        raises) when nothing is cached yet or the DB is unreachable —
        callers should treat that as "go fetch it."
        """
        if gcd_issue_id is None:
            return None
        _ensure_sidecar_loaded()
        key = (int(gcd_issue_id), side, variant)
        cached = _LOCAL_REFERENCE_INDEX.get(key)
        if cached and Path(cached).exists():
            return cached

        if variant != "1":
            return None
        stored = self._query_stored_local_path(int(gcd_issue_id), side)
        if stored and Path(stored).exists():
            _LOCAL_REFERENCE_INDEX[key] = stored
            return stored
        return None

    def list_stored_variants(
        self, gcd_issue_id: Optional[int], side: str = "front"
    ) -> list[tuple[str, str, str]]:
        """Return (variant, local_path, source_url) triples for every
        still-on-disk stored variant of (gcd_issue_id, side), ordered
        oldest-fetched first.

        WO-2026-07-10-F: identity validation walks this list before
        fetching a fresh CoverBrowser candidate, so an already-downloaded
        variant is never refetched. A variant that failed the visual
        identity match for a *different* session may still be exactly
        right for this one, so no per-entry rejection is tracked or
        filtered here — only existence-on-disk excludes a row, same as
        get_stored_reference. source_url ("" for rebuilt-from-scan entries,
        which lose provenance) lets callers dedupe by URL — distinct
        position-based variant labels can resolve to the SAME CoverBrowser
        URL (multiple slug variants x variant_index collide), and comparing
        the same image twice wastes a fetch and a VLM call.
        """
        if gcd_issue_id is None:
            return []
        _ensure_sidecar_loaded()
        entries = _read_raw_sidecar()
        legacy_key = f"{int(gcd_issue_id)}:{side}"
        prefix = f"{legacy_key}:"
        rows: list[tuple[str, str, str, str]] = []
        for key_str, entry in entries.items():
            if key_str == legacy_key:
                variant = "1"
            elif key_str.startswith(prefix):
                variant = key_str[len(prefix):]
            else:
                continue
            local_path = _absolutize_from_index(str(entry.get("path", "")))
            if local_path and Path(local_path).exists():
                rows.append((
                    variant, local_path,
                    str(entry.get("source_url", "") or ""),
                    str(entry.get("stored_at", "")),
                ))
        rows.sort(key=lambda row: row[3])
        return [(variant, local_path, source_url) for variant, local_path, source_url, _ in rows]

    def _query_stored_local_path(self, gcd_issue_id: int, side: str) -> Optional[str]:
        if not self.connection_string:
            return None
        # WO-2026-07-10-F: ensure the app-owned table exists before querying
        # it — this used to warn "relation does not exist" on every lookup
        # in compose because nothing ever created the table. ensure_schema
        # is a per-process no-op after its first attempt.
        self.ensure_schema()
        try:
            with psycopg2.connect(self.connection_string) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT local_path FROM cg_reference_candidates
                        WHERE gcd_issue_id = %s AND side = %s AND local_path <> ''
                        ORDER BY updated_at DESC
                        LIMIT 1
                        """,
                        (gcd_issue_id, side),
                    )
                    row = cur.fetchone()
                    return str(row[0]) if row and row[0] else None
        except Exception as exc:
            self._warn_db_unavailable_once(exc)
            return None

    def store_local_reference(self, candidate: ReferenceCandidate, local_path: str) -> None:
        """Record a locally-saved reference image against its candidate.

        Write-through in three layers: the in-memory index
        (unconditionally), the durable sidecar index file (atomic temp file
        + os.replace — this is the source of durability when the DB is
        down), and a best-effort cg_reference_candidates upsert on top
        (upsert_candidate already guards cleanly when no DB is configured).
        """
        gcd_issue_id = candidate.identity.gcd_issue_id
        if gcd_issue_id is not None:
            variant = candidate.variant or "1"
            _ensure_sidecar_loaded()
            _LOCAL_REFERENCE_INDEX[(int(gcd_issue_id), candidate.side, variant)] = local_path
            entries = _read_raw_sidecar()
            entries[_index_key(int(gcd_issue_id), candidate.side, variant)] = {
                "path": _relativize_for_index(local_path),
                "source_url": candidate.source_url,
                "stored_at": datetime.now(timezone.utc).isoformat(),
            }
            _write_raw_sidecar(entries)
        self.upsert_candidate(candidate, local_path=local_path)

    async def fetch_and_store_reference(
        self,
        candidates: list[ReferenceCandidate],
    ) -> Optional[str]:
        """Download the first candidate that resolves to a real image and cache it locally.

        CoverBrowser variant URLs are guesses built from a title slug (see
        build_coverbrowser_candidates) and are not guaranteed to exist, so
        candidates are tried in order until one downloads successfully.
        Returns the local file path of the first hit, or None when no
        candidate resolves.
        """
        for candidate in candidates:
            local_path = await self._download_reference_candidate(candidate)
            if local_path:
                return local_path
        return None

    async def fetch_and_store_next_variant(
        self,
        candidates: list[ReferenceCandidate],
        tried_variants: Optional[set[str]] = None,
    ) -> Optional[tuple[str, str]]:
        """Like fetch_and_store_reference, but skips already-tried variants
        and returns (variant, local_path) so the caller can record which
        variant it fetched.

        WO-2026-07-10-F: a CoverBrowser variant that visually mismatches one
        submitted photo (e.g. a different printing/promo variant) may still
        be the correct reference for a different copy of the same issue —
        exclusion here is by the caller-supplied tried_variants (session-
        scoped), never a persistent per-entry rejection.

        Dedupes by source_url (2026-07-10 live-run follow-up): multiple
        slug variants x variant_index positions can build the SAME
        CoverBrowser URL, so position labels alone would refetch and
        re-judge an image already handled. A candidate whose URL is already
        stored for this issue+side reuses the stored file under its
        EXISTING variant key instead of refetching; a candidate whose URL
        belongs to a variant already tried this session (under any label),
        or was already attempted earlier in this call, is skipped.
        """
        tried = tried_variants or set()
        gcd_issue_id = candidates[0].identity.gcd_issue_id if candidates else None
        side = candidates[0].side if candidates else "front"
        stored_by_url: dict[str, tuple[str, str]] = {}
        tried_urls: set[str] = set()
        for variant, local_path, source_url in self.list_stored_variants(gcd_issue_id, side):
            if not source_url:
                continue  # rebuilt-from-scan entries lose provenance; "" never matches
            stored_by_url.setdefault(source_url, (variant, local_path))
            if variant in tried:
                tried_urls.add(source_url)
        attempted_urls: set[str] = set()
        for candidate in candidates:
            if candidate.variant in tried:
                attempted_urls.add(candidate.source_url)
                continue
            if candidate.source_url in tried_urls or candidate.source_url in attempted_urls:
                continue
            attempted_urls.add(candidate.source_url)
            stored = stored_by_url.get(candidate.source_url)
            if stored is not None:
                return stored  # same image already on disk — reuse, don't refetch
            local_path = await self._download_reference_candidate(candidate)
            if local_path:
                return candidate.variant, local_path
        return None

    async def _download_reference_candidate(self, candidate: ReferenceCandidate) -> Optional[str]:
        if not external_reference_fetch_enabled():
            return None
        gcd_issue_id = candidate.identity.gcd_issue_id
        if gcd_issue_id is None:
            return None

        dest_dir = REFERENCE_CACHE_DIR / str(gcd_issue_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        variant = candidate.variant or "1"
        filename = f"{candidate.side}.jpg" if variant == "1" else f"{candidate.side}_{variant}.jpg"
        local_path = dest_dir / filename

        try:
            async with httpx.AsyncClient(
                timeout=15.0, headers=_REFERENCE_FETCH_HEADERS
            ) as client:
                response = await client.get(candidate.source_url, follow_redirects=True)
                if response.status_code != 200:
                    logger.debug(
                        "Reference image fetch failed: %s -> %d",
                        candidate.source_url, response.status_code,
                    )
                    return None
                content_type = response.headers.get("content-type", "")
                if "image" not in content_type and len(response.content) <= 1000:
                    logger.debug("Reference candidate not an image: %s (%s)", candidate.source_url, content_type)
                    return None
                local_path.write_bytes(response.content)
        except Exception as exc:
            logger.warning("Reference image download error: %s -> %s", candidate.source_url, exc)
            return None

        self.store_local_reference(candidate, str(local_path))
        return str(local_path)

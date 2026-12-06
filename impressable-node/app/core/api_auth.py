"""
API Key authentication and management.

Provides API key generation, validation, and rate limiting for the public API endpoints.
Backed by SQLite for persistence across restarts.
"""

import hashlib
import os
import secrets
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel

# SQLite-backed storage.  Keep this legacy location unless an explicit
# deployment override is supplied; do not create it while importing routes.
API_KEY_DB_PATH_ENV = "COMIC_GRADER_API_KEY_DB_PATH"
_DB_PATH = Path(__file__).parent.parent / "data" / "api_keys.db"
_db_lock = threading.Lock()
_rate_windows: dict[str, deque] = {}  # key_hash -> deque of timestamps


def _api_key_db_path() -> Path:
    """Resolve storage for each DB operation; deployment environment is expected static."""
    raw = os.getenv(API_KEY_DB_PATH_ENV, "").strip()
    if not raw:
        return _DB_PATH
    override = Path(raw)
    if not override.is_absolute():
        raise RuntimeError(f"{API_KEY_DB_PATH_ENV} must be an absolute path")
    try:
        return override.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f"{API_KEY_DB_PATH_ENV} cannot be resolved") from exc


def _get_db() -> sqlite3.Connection:
    """Open and initialize the API-key database, closing on setup failure."""
    path = _api_key_db_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError("API key database storage directory is unavailable") from exc

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(path))
        conn.execute("""CREATE TABLE IF NOT EXISTS api_keys (
            key_hash TEXT PRIMARY KEY,
            key_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            tier TEXT NOT NULL DEFAULT 'free',
            rate_limit_per_minute INTEGER DEFAULT 10,
            rate_limit_per_month INTEGER DEFAULT 100,
            created_at TEXT NOT NULL,
            last_used_at TEXT,
            requests_this_month INTEGER DEFAULT 0,
            month_key TEXT,
            enabled INTEGER DEFAULT 1,
            description TEXT
        )""")
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise RuntimeError("API key database initialization failed") from exc


class APIKeyInfo(BaseModel):
    """API key metadata."""

    key_id: str
    user_id: str
    tier: str  # free, pro, pro_plus
    rate_limit_per_minute: int
    rate_limit_per_month: int
    created_at: datetime
    last_used_at: Optional[datetime] = None
    requests_this_month: int = 0
    enabled: bool = True


class APIKeyCreate(BaseModel):
    """Request to create a new API key."""

    user_id: str
    tier: str = "free"
    description: Optional[str] = None


def generate_api_key() -> tuple[str, str]:
    """
    Generate a new API key.

    Returns:
        tuple: (api_key, key_hash)
    """
    key_bytes = secrets.token_bytes(32)
    api_key = f"cgapi_{key_bytes.hex()}"
    key_hash = hashlib.sha256(api_key.encode()).hexdigest()
    return api_key, key_hash


def hash_api_key(api_key: str) -> str:
    """Hash an API key for lookup."""
    return hashlib.sha256(api_key.encode()).hexdigest()


async def verify_api_key(
    x_api_key: Optional[str] = Header(None, description="API key for authentication")
) -> Optional[APIKeyInfo]:
    """
    Verify API key from request header.
    Returns None for free tier (no key), validates for premium tiers.
    """
    if not x_api_key:
        return None

    if not x_api_key.startswith("cgapi_"):
        raise HTTPException(status_code=401, detail="Invalid API key format")

    key_hash = hash_api_key(x_api_key)

    with _db_lock:
        conn = _get_db()
        try:
            row = conn.execute("SELECT * FROM api_keys WHERE key_hash = ?", (key_hash,)).fetchone()

            if not row:
                raise HTTPException(status_code=401, detail="Invalid API key")
            if not row["enabled"]:
                raise HTTPException(status_code=401, detail="API key has been disabled")

            # Monthly counter auto-reset
            current_month = datetime.utcnow().strftime("%Y-%m")
            requests_this_month = row["requests_this_month"]
            if row["month_key"] != current_month:
                requests_this_month = 0

            if requests_this_month >= row["rate_limit_per_month"]:
                raise HTTPException(
                    status_code=429,
                    detail=f"Monthly rate limit exceeded ({row['rate_limit_per_month']} requests)",
                )

            # Per-minute sliding window rate limiting
            now = time.time()
            window = _rate_windows.setdefault(key_hash, deque())
            while window and window[0] < now - 60:
                window.popleft()
            if len(window) >= row["rate_limit_per_minute"]:
                raise HTTPException(status_code=429, detail="Per-minute rate limit exceeded")
            window.append(now)

            # Update usage
            conn.execute(
                "UPDATE api_keys SET last_used_at=?, requests_this_month=?, month_key=? WHERE key_hash=?",
                (datetime.utcnow().isoformat(), requests_this_month + 1, current_month, key_hash),
            )
            conn.commit()

            key_info = APIKeyInfo(
                key_id=row["key_id"],
                user_id=row["user_id"],
                tier=row["tier"],
                rate_limit_per_minute=row["rate_limit_per_minute"],
                rate_limit_per_month=row["rate_limit_per_month"],
                created_at=datetime.fromisoformat(row["created_at"]),
                last_used_at=datetime.fromisoformat(row["last_used_at"]) if row["last_used_at"] else None,
                requests_this_month=requests_this_month + 1,
                enabled=bool(row["enabled"]),
            )
            return key_info
        finally:
            conn.close()


def get_rate_limits(tier: str) -> tuple[int, int]:
    """Get rate limits for a subscription tier: (per_minute, per_month)."""
    limits = {"free": (10, 100), "pro": (60, 5000), "pro_plus": (120, 50000)}
    return limits.get(tier, (10, 100))


async def create_api_key(
    user_id: str, tier: str = "free", description: Optional[str] = None
) -> tuple[str, APIKeyInfo]:
    """Create a new API key for a user."""
    api_key, key_hash = generate_api_key()
    rpm, rpm_month = get_rate_limits(tier)
    now = datetime.utcnow()

    with _db_lock:
        conn = _get_db()
        try:
            conn.execute(
                """INSERT INTO api_keys (key_hash, key_id, user_id, tier, rate_limit_per_minute,
                   rate_limit_per_month, created_at, month_key, enabled, description)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                (key_hash, key_hash[:16], user_id, tier, rpm, rpm_month,
                 now.isoformat(), now.strftime("%Y-%m"), description),
            )
            conn.commit()
        finally:
            conn.close()

    key_info = APIKeyInfo(
        key_id=key_hash[:16],
        user_id=user_id,
        tier=tier,
        rate_limit_per_minute=rpm,
        rate_limit_per_month=rpm_month,
        created_at=now,
        enabled=True,
    )
    return api_key, key_info


async def revoke_api_key(key_id: str, user_id: str) -> bool:
    """Revoke an API key."""
    with _db_lock:
        conn = _get_db()
        try:
            result = conn.execute(
                "UPDATE api_keys SET enabled=0 WHERE key_id=? AND user_id=?",
                (key_id, user_id),
            )
            conn.commit()
            return result.rowcount > 0
        finally:
            conn.close()


async def list_user_keys(user_id: str) -> list[APIKeyInfo]:
    """List all active API keys for a user."""
    with _db_lock:
        conn = _get_db()
        try:
            rows = conn.execute(
                "SELECT * FROM api_keys WHERE user_id=? AND enabled=1", (user_id,)
            ).fetchall()
            return [
                APIKeyInfo(
                    key_id=row["key_id"],
                    user_id=row["user_id"],
                    tier=row["tier"],
                    rate_limit_per_minute=row["rate_limit_per_minute"],
                    rate_limit_per_month=row["rate_limit_per_month"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    last_used_at=datetime.fromisoformat(row["last_used_at"]) if row["last_used_at"] else None,
                    requests_this_month=row["requests_this_month"],
                    enabled=True,
                )
                for row in rows
            ]
        finally:
            conn.close()

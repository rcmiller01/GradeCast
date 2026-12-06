"""
S3 Client Helper for Premium Pipeline.

Handles:
  - Generating presigned PUT URLs for direct browser-to-S3 uploads
  - Generating presigned GET URLs for temporary read access
  - Writing/reading JSON result objects to S3
  - Stubbing out (no-op JSON storage) when S3 is not configured

S3 key conventions:
  Image uploads:  uploads/{user_id}/{job_id}/{comic_key}__{slot}__{timestamp}.jpg
  Result JSON:    results/{user_id}/{job_id}/final_result.json

Environment variables:
  S3_BUCKET          - bucket name (required for real S3)
  AWS_REGION         - defaults to us-east-1
  AWS_ACCESS_KEY_ID  - or use instance profile
  AWS_SECRET_ACCESS_KEY

When S3_BUCKET is not set the module operates in "local stub" mode:
  presign_put  → returns a localhost stub URL (not callable)
  save_result  → saves to local filesystem under data/premium_results/
  load_result  → reads from local filesystem
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def normalize_bucket_name(value: Optional[str]) -> Optional[str]:
    """Return a boto3-compatible bucket name from a plain or s3:// value."""
    if not value:
        return None
    cleaned = value.strip()
    if cleaned.startswith("s3://"):
        cleaned = cleaned[5:]
    return cleaned.strip("/") or None


S3_BUCKET: Optional[str] = normalize_bucket_name(
    os.getenv("S3_BUCKET") or os.getenv("S3_BUCKET_NAME")
)
AWS_REGION: str = os.getenv("AWS_REGION", "us-east-1")
S3_ENDPOINT_URL: Optional[str] = (
    os.getenv("S3_ENDPOINT_URL") or os.getenv("AWS_ENDPOINT_URL")
)
S3_FORCE_PATH_STYLE: bool = (
    os.getenv("S3_FORCE_PATH_STYLE", "false").lower() in {"1", "true", "yes", "on"}
    or bool(S3_ENDPOINT_URL)
)
S3_UPLOAD_MODE: str = os.getenv("S3_UPLOAD_MODE", "direct").strip().lower()
PUBLIC_API_URL: Optional[str] = os.getenv("PUBLIC_API_URL")
PRESIGN_EXPIRY_SECONDS: int = 3600  # 1 hour

LOCAL_RESULTS_DIR = Path(
    os.getenv("PREMIUM_RESULTS_DIR",
              str(Path(__file__).resolve().parents[2] / "data" / "premium_results"))
)

# ---------------------------------------------------------------------------
# boto3 lazy init
# ---------------------------------------------------------------------------

_s3_client: Any = None


def _get_s3():
    """Return a real boto3 S3 client or None if unavailable."""
    global _s3_client
    if _s3_client is not None:
        return _s3_client
    try:
        import boto3
        from botocore.config import Config

        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if S3_FORCE_PATH_STYLE else "auto"},
        )
        _s3_client = boto3.client(
            "s3",
            region_name=AWS_REGION,
            endpoint_url=S3_ENDPOINT_URL,
            config=config,
        )
        logger.info(
            "S3 client: configured (bucket=%s endpoint=%s path_style=%s)",
            S3_BUCKET,
            S3_ENDPOINT_URL or "aws",
            S3_FORCE_PATH_STYLE,
        )
    except ImportError:
        logger.info("S3 client: boto3 not installed — using local stub")
        _s3_client = None
    except Exception as exc:  # noqa: BLE001
        logger.info("S3 client: boto3 error (%s) — using local stub", exc)
        _s3_client = None
    return _s3_client


_get_s3_client = _get_s3


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

def slugify(text: str) -> str:
    """Convert arbitrary text to a URL/filename-safe slug."""
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")[:50]


def build_comic_key(title: str, issue_number: str) -> str:
    """
    Build the comic_key component of an S3 key.
    e.g. "Amazing Spider-Man #300" → "amazing_spider_man_#300"
    Unknowns use placeholders so the structure is always predictable.
    """
    title_slug = slugify(title) if title else "unknown_title"
    issue_slug = issue_number.strip() if issue_number else "unknown_issue"
    return f"{title_slug}_#{issue_slug}"


def build_image_s3_key(
    user_id: str,
    job_id: str,
    comic_key: str,
    slot: str,
    timestamp: Optional[int] = None,
) -> str:
    """
    Canonical S3 key for an uploaded slot image.
    Format: uploads/{user_id}/{job_id}/{comic_key}__{slot}__{timestamp}.jpg
    """
    ts = timestamp or int(time.time())
    return f"uploads/{user_id}/{job_id}/{comic_key}__{slot}__{ts}.jpg"


def build_result_s3_key(user_id: str, job_id: str) -> str:
    """Canonical S3 key for a job's final result JSON."""
    return f"results/{user_id}/{job_id}/final_result.json"


# ---------------------------------------------------------------------------
# Presigned URL generation
# ---------------------------------------------------------------------------

def presign_put(s3_key: str, content_type: str = "image/jpeg") -> str:
    """
    Generate a presigned S3 PUT URL for direct browser upload.
    Returns a stub URL when S3 is not configured.
    """
    if S3_UPLOAD_MODE == "proxy":
        return proxy_upload_url(s3_key)

    s3 = _get_s3()
    if s3 and S3_BUCKET:
        try:
            url = s3.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": S3_BUCKET,
                    "Key": s3_key,
                    "ContentType": content_type,
                },
                ExpiresIn=PRESIGN_EXPIRY_SECONDS,
            )
            return url
        except Exception as exc:  # noqa: BLE001
            logger.warning("presign_put failed: %s", exc)

    # Local stub: return a backend proxy URL so dev can still test the flow.
    # The frontend will PUT to this endpoint and the backend will persist it.
    return proxy_upload_url(s3_key)


def proxy_upload_url(s3_key: str) -> str:
    """Return the local API upload-proxy URL for an object key."""
    if PUBLIC_API_URL:
        base_url = PUBLIC_API_URL.rstrip("/")
    else:
        # Lazy import avoids binding settings during test collection.
        from app.config import Settings

        settings = Settings()
        host = settings.bind_host
        if host in {"0.0.0.0", "::"}:
            host = "localhost"
        base_url = f"http://{host}:{settings.bind_port}"
    return f"{base_url}/premium/dev-upload/{quote(s3_key, safe='/')}"


def put_bytes(
    s3_key: str,
    data: bytes,
    content_type: str = "application/octet-stream",
    bucket: Optional[str] = None,
) -> str:
    """Write raw bytes to S3/RustFS and return the key used."""
    target_bucket = normalize_bucket_name(bucket) or S3_BUCKET
    s3 = _get_s3()
    if not s3 or not target_bucket:
        raise RuntimeError("S3 client or bucket is not configured")
    s3.put_object(
        Bucket=target_bucket,
        Key=s3_key,
        Body=data,
        ContentType=content_type,
    )
    return s3_key


def get_bytes(s3_key: str, bucket: Optional[str] = None) -> bytes:
    """Read raw bytes from S3/RustFS."""
    target_bucket = normalize_bucket_name(bucket) or S3_BUCKET
    s3 = _get_s3()
    if not s3 or not target_bucket:
        raise RuntimeError("S3 client or bucket is not configured")
    resp = s3.get_object(Bucket=target_bucket, Key=s3_key)
    return resp["Body"].read()


def presign_get(s3_key: str) -> str:
    """Generate a presigned GET URL.  Returns empty string on failure."""
    s3 = _get_s3()
    if s3 and S3_BUCKET:
        try:
            return s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": S3_BUCKET, "Key": s3_key},
                ExpiresIn=PRESIGN_EXPIRY_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("presign_get failed: %s", exc)
    return ""


# ---------------------------------------------------------------------------
# JSON result storage
# ---------------------------------------------------------------------------

def save_result(user_id: str, job_id: str, result: Dict) -> str:
    """
    Write a final result dict to S3 (or local fallback).
    Returns the S3 key / local path used.
    """
    s3_key = build_result_s3_key(user_id, job_id)
    payload = json.dumps(result, indent=2)

    s3 = _get_s3()
    if s3 and S3_BUCKET:
        try:
            s3.put_object(
                Bucket=S3_BUCKET,
                Key=s3_key,
                Body=payload.encode(),
                ContentType="application/json",
            )
            logger.info("Saved result to s3://%s/%s", S3_BUCKET, s3_key)
            return s3_key
        except Exception as exc:  # noqa: BLE001
            logger.warning("S3 put_object failed (%s), falling back to local", exc)

    # Local fallback
    local_path = LOCAL_RESULTS_DIR / user_id / job_id / "final_result.json"
    local_path.parent.mkdir(parents=True, exist_ok=True)
    local_path.write_text(payload)
    logger.info("Saved result locally: %s", local_path)
    return str(local_path)


def load_result(user_id: str, job_id: str) -> Optional[Dict]:
    """Load final result from S3 or local fallback.  Returns None if not found."""
    s3_key = build_result_s3_key(user_id, job_id)
    s3 = _get_s3()
    if s3 and S3_BUCKET:
        try:
            resp = s3.get_object(Bucket=S3_BUCKET, Key=s3_key)
            return json.loads(resp["Body"].read())
        except Exception:  # noqa: BLE001
            pass

    local_path = LOCAL_RESULTS_DIR / user_id / job_id / "final_result.json"
    if local_path.exists():
        return json.loads(local_path.read_text())
    return None

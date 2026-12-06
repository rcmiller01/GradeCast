"""The hosted detection service (alpha plan M3, item 3.4; decision D7, "Subscription endpoint").

A self-hosted copy that has no trained models sends each photo here with its subscription key
(app/harness/remote_detector.py) and gets back the raw proposals this service's RF-DETR models make,
already held to this service's own per-family floors. The models, their records and the floors stay on
the service; only the proposals leave it.

- POST /v1/detect, multipart `image` and `view`, `Authorization: Bearer <key>`: the predictions.
- GET /v1/usage, with the key: this month's count of photos and the key's monthly allowance.
- GET /health: up, and how many models are loaded. No key needed.

Keys are stored only as their SHA-256 in a JSON file (scripts/detector_keys.py issues them, each shown
once). Every photo the models ran on is counted against its key and month in a small SQLite file; a
photo refused before detection or one the models failed on is not counted. A key over its monthly
allowance is refused before any model runs.
"""
# No `from __future__ import annotations` here: it turns the route annotations into strings FastAPI
# cannot read (CONTRIBUTING.md).
import datetime as dt
import hashlib
import io
import json
import logging
import math
import os
import secrets
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.services.region_score_floors import CONFIG_PATH, active_floor_set, floor_family

logger = logging.getLogger(__name__)

SCHEMA = "gradecast_detect_v1"
KEY_PREFIX = "gcd_"
VIEWS = ("front_flat", "back_flat", "front_angled", "back_angled", "centerfold")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _month(now: Optional[dt.datetime] = None) -> str:
    return (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m")


# --- keys --------------------------------------------------------------------------------------------

class KeyStore:
    """Subscription keys, kept as hashes in one JSON file. A key's id is the start of its hash."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> Dict[str, Dict[str, Any]]:
        if not self.path.exists():
            return {}
        return dict(json.loads(self.path.read_text()).get("keys") or {})

    def _write(self, keys: Mapping[str, Mapping[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps({"schema": "gradecast_detector_keys_v1", "keys": keys}, indent=1, sort_keys=True))
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.path)

    def issue(self, label: str, monthly_images: Optional[int] = None) -> str:
        """A new key, returned this once."""
        key = KEY_PREFIX + secrets.token_urlsafe(30)
        with self._lock:
            keys = self._read()
            keys[_hash(key)] = {"label": label, "monthly_images": monthly_images, "enabled": True,
                                "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            self._write(keys)
        return key

    def check(self, key: Optional[str]) -> Optional[Dict[str, Any]]:
        """The key's record (with its id), or None for an unknown or revoked key."""
        if not key or not key.startswith(KEY_PREFIX):
            return None
        digest = _hash(key)
        record = self._read().get(digest)
        if not record or not record.get("enabled"):
            return None
        return {**record, "id": digest[:12]}

    def list(self) -> List[Dict[str, Any]]:
        return [{"id": digest[:12], **record} for digest, record in sorted(self._read().items(),
                                                                          key=lambda item: item[1].get("created", ""))]

    def _update(self, key_id: str, **changes: Any) -> bool:
        with self._lock:
            keys = self._read()
            found = [digest for digest in keys if digest.startswith(key_id)] if len(key_id) >= 8 else []
            if len(found) != 1:
                return False
            keys[found[0]].update(changes)
            self._write(keys)
            return True

    def revoke(self, key_id: str) -> bool:
        return self._update(key_id, enabled=False)

    def set_limit(self, key_id: str, monthly_images: Optional[int]) -> bool:
        return self._update(key_id, monthly_images=monthly_images)


# --- metering ----------------------------------------------------------------------------------------

class Meter:
    """Photos detected per key and month, in SQLite so a count survives a restart."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS usage (key_id TEXT NOT NULL, month TEXT NOT NULL, "
                       "images INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (key_id, month))")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def take(self, key_id: str, month: str, limit: Optional[int]) -> bool:
        """Count one photo unless the key is at its allowance. True when counted."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO usage (key_id, month, images) VALUES (?, ?, 0)", (key_id, month))
            if limit is None:
                db.execute("UPDATE usage SET images = images + 1 WHERE key_id = ? AND month = ?", (key_id, month))
                counted = True
            else:
                counted = db.execute("UPDATE usage SET images = images + 1 WHERE key_id = ? AND month = ? "
                                     "AND images < ?", (key_id, month, int(limit))).rowcount == 1
            db.execute("COMMIT")
            return counted

    def give_back(self, key_id: str, month: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE usage SET images = MAX(images - 1, 0) WHERE key_id = ? AND month = ?", (key_id, month))

    def used(self, key_id: str, month: str) -> int:
        with self._connect() as db:
            row = db.execute("SELECT images FROM usage WHERE key_id = ? AND month = ?", (key_id, month)).fetchone()
        return int(row[0]) if row else 0


# --- floors ------------------------------------------------------------------------------------------

def service_floors(config_path: Path = CONFIG_PATH) -> Tuple[Optional[str], Dict[str, float]]:
    """The set PREMIUM_REGION_SCORE_FLOORS names in the floors file: (name, floors), or (None, {})."""
    floor_set = active_floor_set(config_path)
    return (floor_set.name, dict(floor_set.floors)) if floor_set else (None, {})


def keep(row: Mapping[str, Any], floors: Mapping[str, float]) -> bool:
    """A raw prediction leaves the service when its family has no floor or it reaches it."""
    floor = floors.get(floor_family(row.get("class_name")))
    return floor is None or float(row.get("confidence") or 0.0) >= floor


def _plain(value: Any) -> Any:
    """JSON-safe copy: numpy numbers become Python ones; NaN and infinity become None."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "item") and callable(value.item):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# --- the app -----------------------------------------------------------------------------------------

def create_app(*, detectors: Sequence[Any], models: Iterable[Mapping[str, Any]], keys: KeyStore, meter: Meter,
               floors: Optional[Mapping[str, float]] = None, floor_set: Optional[str] = None):
    from fastapi import FastAPI, File, Form, Request, UploadFile
    from fastapi.responses import JSONResponse
    from PIL import Image

    from app.models.premium import ViewSlot

    model_list = [dict(model) for model in models]
    model_sha = {str(model.get("model_id")): str(model.get("sha256") or "") for model in model_list}
    floors = dict(floors or {})
    app = FastAPI(title="GradeCast detection", docs_url=None, redoc_url=None, openapi_url=None)

    def refuse(status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(status_code=status, content={"code": code, "message": message})

    def caller(request: Request) -> Optional[Dict[str, Any]]:
        header = request.headers.get("authorization", "")
        scheme, _, key = header.partition(" ")
        return keys.check(key.strip()) if scheme.lower() == "bearer" else None

    @app.get("/health")
    async def health() -> Dict[str, Any]:
        return {"ok": True, "models": len(model_list)}

    @app.get("/v1/usage")
    async def usage(request: Request):
        record = caller(request)
        if record is None:
            return refuse(401, "key_invalid", "This key is not valid.")
        month = _month()
        return {"month": month, "images": meter.used(record["id"], month), "monthly_images": record.get("monthly_images")}

    @app.post("/v1/detect")
    async def detect(request: Request, image: UploadFile = File(...), view: str = Form(...)):
        record = caller(request)
        if record is None:
            return refuse(401, "key_invalid", "This key is not valid.")
        if view not in VIEWS:
            return refuse(400, "view_invalid", f"view must be one of {', '.join(VIEWS)}.")
        try:
            photo = Image.open(io.BytesIO(await image.read()))
            photo.load()
            photo = photo.convert("RGB")
        except Exception:
            return refuse(400, "image_invalid", "The image could not be read.")
        month = _month()
        if not meter.take(record["id"], month, record.get("monthly_images")):
            return refuse(429, "allowance_used", f"This key has used its allowance of {record.get('monthly_images')} "
                                                 f"photos for {month}.")
        slot = ViewSlot(view)
        rows: List[Dict[str, Any]] = []
        try:
            for detector in detectors:
                model_id = str(getattr(detector, "_model_id", ""))
                for row in await detector.detect_raw(photo, slot):
                    rows.append({**row, "model_id": model_id, "model_sha256": model_sha.get(model_id, "")})
        except Exception as exc:
            meter.give_back(record["id"], month)
            logger.error("Detection failed for key %s: %s", record["id"], type(exc).__name__)
            return refuse(502, "detection_failed", "The models could not run on this photo. It was not counted.")
        kept = [_plain(row) for row in rows if keep(row, floors)]
        logger.info("detect key=%s view=%s raw=%d kept=%d", record["id"], view, len(rows), len(kept))
        return {"schema": SCHEMA, "view": view, "floor_set": floor_set,
                "models": model_list, "predictions": kept}

    return app

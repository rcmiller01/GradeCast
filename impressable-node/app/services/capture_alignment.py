"""Recover absent flat/angle registrations on an older capture's next reviewed lock.

Only CPU feature matching on the verified original JPEGs. The old worker record,
submitted photos, labels and previous locks are never modified. A new worker's
positive or negative registration always takes precedence.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import os
import threading

import cv2
import numpy as np
from PIL import Image, ImageOps

from app.models.db_models import CaptureAsset, CaptureAuditReview, CaptureJob
from app.services.audit_view_matches import SIDES
from app.services.locked_regions import register_views

_LOG = logging.getLogger(__name__)
_ONE_AT_A_TIME = threading.Lock()
_LONG_SIDE = 1600


@dataclass(frozen=True)
class _Photo:
    slot: str
    asset_id: str
    revision: int
    object_key: str
    sha256: str
    byte_size: int
    native: tuple[int, int]
    frame: tuple[int, int]

    def matches(self, item):
        return all(item.get(k) == getattr(self, k) for k in
                   ("slot", "asset_id", "revision", "object_key", "sha256", "byte_size"))

    def load(self, store):
        if not 0 < self.byte_size <= int(os.getenv("CAPTURE_MAX_JPEG_BYTES", str(50 * 1024 * 1024))):
            raise ValueError("JPEG is outside the capture size limit")
        raw = store.read(self.object_key)
        if len(raw) != self.byte_size or hashlib.sha256(raw).hexdigest() != self.sha256:
            raise ValueError("JPEG differs from the archived receipt")
        with Image.open(io.BytesIO(raw)) as src:
            if (src.format not in ("JPEG", "MPO") or src.size != self.native
                    or src.width * src.height > int(os.getenv("CAPTURE_MAX_IMAGE_PIXELS", "100000000"))):
                raise ValueError("Unexpected native frame")
            src.draft("RGB", (_LONG_SIDE, _LONG_SIDE))
            image = ImageOps.exif_transpose(src)
            w, h = self.frame
            if min(w, h) <= 0 or abs(image.width * h / (image.height * w) - 1) > .005:
                raise ValueError("Original and review frames disagree")
            image.thumbnail((_LONG_SIDE, _LONG_SIDE), Image.Resampling.LANCZOS)
            return cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)


def _register(store, flat, angle):
    left, right = flat.load(store), angle.load(store)
    match = register_views(right, left)
    if match is None:
        return {"status": "registration_failed_independent_views"}
    # Map the working pixels back into the worker's saved view dimensions.
    to_flat = np.diag([flat.frame[0] / left.shape[1], flat.frame[1] / left.shape[0], 1.])
    from_angle = np.diag([right.shape[1] / angle.frame[0], right.shape[0] / angle.frame[1], 1.])
    matrix = to_flat @ match["angled_to_flat"] @ from_angle
    if not np.isfinite(matrix).all():
        raise ValueError("Unusable registration")
    return {
        "status": "anchored", "policy": match["policy"], "matches": match["matches"],
        "inliers": match["inliers"], "angled_to_flat": matrix.tolist(),
        "flat_size": list(flat.frame), "angled_size": list(angle.frame),
        "image_sha256": {flat.slot: flat.sha256, angle.slot: angle.sha256},
    }


def _unavailable(flat_angle_sides):
    return {flat: {"status": "archive_unavailable", "origin": "archived_capture", "angled_view": angle}
            for flat, angle in flat_angle_sides}


def _recover(store, manifest_key, submission_id, job_id, pairs):
    """No ORM objects or database work in this thread. Never use paths supplied by a client."""
    try:
        manifest = json.loads(store.read(manifest_key))
        if "schema_version" not in manifest and "assets" not in manifest:
            # Pre-manifest imports have only the stricter photo-overlap rule.
            return {}
        if (manifest["schema_version"] != "capture_manifest_v1"
                or (manifest["submission_id"], manifest["job_id"]) != (submission_id, job_id)):
            raise ValueError("Archive is for a different capture")
        assets = manifest["assets"]
    except Exception as exc:
        _LOG.warning("Archived alignment manifest unavailable (%s)", type(exc).__name__)
        return _unavailable((f.slot, a.slot) for f, a in pairs)
    results = {}
    for flat, angle in pairs:
        try:
            for photo in (flat, angle):
                entry, = (row for row in assets if row["slot"] == photo.slot)
                if not photo.matches(entry):
                    raise ValueError("The active revision differs from the graded one")
            with _ONE_AT_A_TIME:
                registration = _register(store, flat, angle)
        except Exception as exc:
            # Retain both observations and the reviewer's ability to link them.
            _LOG.warning("Archived alignment unavailable for %s (%s)", flat.slot, type(exc).__name__)
            registration = {"status": "archive_unavailable"}
        results[flat.slot] = {**registration, "origin": "archived_capture", "angled_view": angle.slot}
    return results


async def recover_at_lock(db, store, source, result, sessions, proposals, choices):
    """Only consider sides with still-unmatched observations of the same kind."""
    telemetry = result.telemetry_snapshot or {}
    if not source.submission_id or "staged_judge_images" in telemetry:
        return
    saved = telemetry.get("audit_registrations") or {}
    by_id = {s.audit_session_id: s.view for s in sessions}
    reserved = {(SIDES[view], target) for (view, _), target in choices.items() if target}
    families = defaultdict(set)
    for p in proposals:
        view = by_id[p.audit_session_id]
        key = view, p.proposal_id
        if p.status == "accepted" and p.family != "custom" and key not in choices and key not in reserved:
            families[view].add(p.family)
    needed = [(f, a) for a, f in SIDES.items() if f not in saved and families[f] & families[a]]
    if not needed:
        return
    owner = dict(user_id=source.user_id, submission_id=source.submission_id)
    uris = {s.view: s.submitted_cover_image_uri for s in sessions
            if s.user_id == source.user_id and s.submission_id == source.submission_id}
    frames = {v.view.value: (v.image_width, v.image_height) for v in result.views}
    photos = {}
    for a in db.query(CaptureAsset).filter_by(**owner, state="current").all():
        if a.slot in frames and uris.get(a.slot) == f"capture_asset:{source.submission_id}:{a.id}":
            photos[a.slot] = _Photo(a.slot, a.id, a.revision, a.object_key, a.sha256, a.byte_size,
                                    (a.raw_width, a.raw_height), frames[a.slot])
    pairs = [(photos[f], photos[a]) for f, a in needed if f in photos and a in photos]
    recovered = _unavailable((f, a) for f, a in needed if f not in photos or a not in photos)
    if pairs:
        review = db.query(CaptureAuditReview).filter_by(**owner, state="completed").one_or_none()
        job = (db.query(CaptureJob).filter_by(**owner, id=review.job_id, state="complete").one_or_none()
               if review else None)
        if not job:
            recovered = _unavailable(needed)
        else:
            if store is None:
                from app.services.capture_object_store import get_capture_object_store
                store = get_capture_object_store()
            recovered.update(await asyncio.to_thread(
                _recover, store, job.manifest_object_key, source.submission_id, job.id, pairs))
    if recovered:
        result.telemetry_snapshot = {**telemetry, "audit_registrations": {**saved, **recovered}}

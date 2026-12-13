"""Exercise real alignment without grading calls, production images or changes to earlier locks."""
import hashlib
import io
import json

import cv2
import numpy as np
from PIL import Image
import pytest

from app.models.db_models import CaptureAsset, CaptureJob, PremiumGradeRecord
from app.services import capture_audit_queue as queue
from tests.test_audit_integrity import draft, edit, finish
from tests.test_audit_view_matches import choose, mark
from tests.test_capture_result import db  # noqa: F401
from tests.test_locked_regions import textured


def encode(image, exif=1):
    stream = io.BytesIO()
    tag = Image.Exif()
    tag[274] = exif
    Image.fromarray(image).save(stream, format="JPEG", quality=93, exif=tag)
    return stream.getvalue()


def legacy(db, *, side="front", broken=None, choice=None, same_shape=False):
    flat, angle = side + "_flat", side + "_angled"

    def configure(result):
        if not same_shape:
            view = next(v for v in result.views if v.view.value == angle)
            view.image_width, view.image_height = 1200, 900
        if broken == "worker":
            result.telemetry_snapshot = {"audit_registrations": {flat: {
                "status": "registration_failed_independent_views", "angled_view": angle}}}

    sub, store, body = draft(db, configure=configure)
    job = db.query(CaptureJob).one()
    original = store.read
    raw, reads = {}, []
    jpg = textured(900, 1200)
    manifest = {"schema_version": "capture_manifest_v1", "job_id": job.id, "submission_id": sub.id, "assets": []}
    for asset in db.query(CaptureAsset).filter(CaptureAsset.slot.in_([flat, angle])):
        image = jpg
        if asset.slot == angle:
            if broken == "weak":
                image = np.full_like(jpg, 122)
            if same_shape:
                image = cv2.warpAffine(image, np.float32([[1, 0, 90], [0, 1, 0]]), (900, 1200))
            else:
                asset.exif_orientation = 6
        photo = encode(image, asset.exif_orientation or 1)
        asset.sha256, asset.byte_size = hashlib.sha256(photo).hexdigest(), len(photo)
        raw[asset.object_key] = photo
        row = {"asset_id": asset.id, "slot": asset.slot, "revision": asset.revision, "object_key": asset.object_key,
               "sha256": asset.sha256, "byte_size": len(photo), "mime_type": "image/jpeg"}
        manifest["assets"].append(row)
        if asset.slot == angle:
            if broken == "hash":
                raw[asset.object_key] = photo[:-1] + b"x"
            if broken == "missing":
                raw[asset.object_key] = None
            if broken == "asset":
                row["asset_id"] = "old-revision"
            if broken == "owner":
                asset.user_id = "someone-else"
    if broken == "job":
        manifest["job_id"] = "wrong"
    db.commit()

    def read(key):
        if key == job.manifest_object_key:
            return json.dumps(manifest).encode()
        if key in raw:
            reads.append(key)
            if raw[key] is None:
                raise FileNotFoundError()
            return raw[key]
        return original(key)

    store.read = read
    mark(body, flat, "flat", [90, 100, 160, 175], band=2)
    angle_box = [190, 100, 260, 175] if same_shape else [825, 90, 900, 160]
    proposal = mark(body, angle, "angle", angle_box, band=5)
    if choice:
        case = next(c for c in body.cases if c.view.value == angle)
        case.proposals = [choose(proposal, choice, "flat" if choice == "same" else None)]
    return sub, store, body, reads


@pytest.mark.parametrize("side,same_shape", [("front", False), ("back", False), ("front", True)])
def test_legacy_capture_aligns_at_lock_once_and_preserves_the_draft_and_photos(db, side, same_shape):
    sub, store, body, reads = legacy(db, side=side, same_shape=same_shape)
    source = db.query(PremiumGradeRecord).one()
    before = json.dumps(source.grade_result, sort_keys=True)
    assert not reads
    shown, locked = finish(db, sub, store, body)
    assert locked.grade_result["defect_count"] == 1 and shown["grade"] == "6.5"
    assert len(reads) == 2 and len(set(reads)) == 2
    assert json.dumps(source.grade_result, sort_keys=True) == before
    receipt = locked.telemetry_snapshot["audit_registrations"][side + "_flat"]
    assert receipt["origin"] == "archived_capture" and receipt["inliers"] >= 150
    assert len(receipt["image_sha256"]) == 2
    assert receipt == locked.grade_result["telemetry_snapshot"]["audit_registrations"][side + "_flat"]
    assert locked.telemetry_snapshot["audit_view_matches"]["pairs"][0]["resolved"]["band"] == 5
    queue.reopen_review(db, "owner", sub.id)
    _, second = finish(db, sub, store, edit(db, store, sub))
    assert second.grade_result["defect_count"] == 1 and len(reads) == 2


@pytest.mark.parametrize("broken", ["job", "owner", "asset", "hash", "weak", "missing", "worker"])
def test_never_guess_a_rotation_from_stale_wrong_missing_or_failed_evidence(db, broken):
    sub, store, body, reads = legacy(db, broken=broken)
    _, record = finish(db, sub, store, body)
    assert record.grade_result["defect_count"] == 2
    assert not record.telemetry_snapshot["audit_view_matches"]["pairs"]
    if broken in {"job", "owner", "asset", "worker"}:
        assert not reads
    if broken in {"weak", "hash", "missing"}:
        assert reads


@pytest.mark.parametrize("choice,count", [("distinct", 2), ("same", 1)])
def test_explicit_decision_requires_no_archive_reads(db, choice, count):
    sub, store, body, reads = legacy(db, choice=choice)
    _, record = finish(db, sub, store, body)
    assert record.grade_result["defect_count"] == count and not reads


@pytest.mark.parametrize("broken", ["job", "owner", "asset", "hash", "missing", "worker"])
def test_an_unverified_archive_cannot_match_on_apparent_overlap(db, broken):
    sub, store, body, _ = legacy(db, same_shape=True, broken=broken)
    angle = next(c for c in body.cases if c.view.value == "front_angled")
    angle.proposals[0].bbox = [90, 100, 160, 175]
    _, record = finish(db, sub, store, body)
    assert record.grade_result["defect_count"] == 2

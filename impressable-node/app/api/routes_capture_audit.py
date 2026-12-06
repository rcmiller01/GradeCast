"""Queue and review endpoints under the existing authenticated capture boundary."""

from typing import Literal
import io
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session
from app.core.auth import get_current_user
from app.core.database import get_db
from app.core.limiter import limiter
from app.models.capture_audit import CaptureAuditSave, ComicIdentityCorrection
from app.models.db_models import CaptureAsset
from app.services import capture_audit_queue, capture_identity, capture_result, capture_retry
from app.services.capture_intake import owned_submission
from app.services.capture_object_store import CaptureObjectStore, get_capture_object_store

router = APIRouter()

# Five-view reviews retain before/after geometry and the full human edit ledger.
# A normal detailed review can exceed 4 MiB; keep a finite transport bound
# without forcing the client to discard decisions or history to resume saving.
MAX_REVIEW_SNAPSHOT_BYTES = 16 * 1024 * 1024


def no_store(response):
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"


@router.get("/{submission_id}/assets/{asset_id}/thumbnail")
@limiter.limit("120/minute")
def get_thumbnail(
    request: Request, submission_id: str, asset_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(get_capture_object_store),
):
    asset = db.query(CaptureAsset).filter_by(id=asset_id, submission_id=submission_id, user_id=user["user_id"]).first()
    if asset is None:
        raise HTTPException(404, "Capture photo not found")
    try:
        with Image.open(io.BytesIO(store.read(asset.object_key))) as original:
            preview = ImageOps.exif_transpose(original)
            preview.thumbnail((192, 256))
            output = io.BytesIO()
            preview.convert("RGB").save(output, format="JPEG", quality=75)
    except (KeyError, OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise HTTPException(503, "Cover preview temporarily unavailable") from exc
    response = Response(output.getvalue(), media_type="image/jpeg")
    no_store(response)
    return response


@router.get("/audit-queue")
@limiter.limit("60/minute")
async def list_queue(
    request: Request, response: Response,
    state: Literal["all", "waiting", "ready", "in_review", "processing", "uploading", "needs_attention", "completed",
                   "locked_in", "retired"] = "waiting",
    cursor: str | None = Query(None, max_length=500), limit: int = Query(50, ge=1, le=100),
    # "newest" is for History: every upload of the account, the latest first.
    order: Literal["oldest", "newest"] = "oldest",
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    no_store(response)
    return capture_audit_queue.list_queue(db, user["user_id"], state, cursor, limit, newest_first=order == "newest")


@router.get("/{submission_id}/review")
@limiter.limit("60/minute")
async def get_review(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(get_capture_object_store),
):
    no_store(response)
    return capture_audit_queue.read_review(db, store, user["user_id"], submission_id)


@router.put("/{submission_id}/identity")
@limiter.limit("30/minute")
def correct_identity(
    request: Request, response: Response, submission_id: str, body: ComicIdentityCorrection,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Say what comic this is (alpha plan M2.7): the owner's correction of what the cover was read as.

    It is kept beside the reading, never over it, and from then on names the comic in the audit, the
    result, History and the collection entry.
    """
    no_store(response)
    submission = owned_submission(db, user["user_id"], submission_id, lock=True)
    view = capture_identity.correct(
        db, submission, title=body.title, issue_number=body.issue_number, publisher=body.publisher,
        year=body.year, gcd_issue_id=body.gcd_issue_id,
    ) if body.title.strip() else None
    if view is None:
        raise HTTPException(422, "A comic needs a title")
    db.commit()
    return view


@router.put("/{submission_id}/review")
@limiter.limit("120/minute")
async def put_review(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(get_capture_object_store),
):
    no_store(response)
    # Bound the body before JSON/model parsing, including chunked requests.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_REVIEW_SNAPSHOT_BYTES:
            raise HTTPException(413, "Review snapshot exceeds 16 MiB")
        raw.extend(chunk)
    try:
        body = CaptureAuditSave.model_validate_json(bytes(raw))
    except ValueError as exc:
        raise HTTPException(422, "Invalid review snapshot") from exc
    return capture_audit_queue.save_review(db, store, user["user_id"], submission_id, body)


@router.post("/{submission_id}/review/reopen")
@limiter.limit("10/minute")
async def reopen_review(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Reopen the owner's completed audit, answers kept; a locked grade stops showing until it is locked again."""
    no_store(response)
    return capture_audit_queue.reopen_review(db, user["user_id"], submission_id)


@router.post("/{submission_id}/lock-in")
@limiter.limit("30/minute")
async def lock_in(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """The owner is done with a graded comic: off the Completed list, kept in History and the collection."""
    no_store(response)
    return capture_audit_queue.lock_in(db, user["user_id"], submission_id)


@router.post("/{submission_id}/queue/remove")
@limiter.limit("30/minute")
async def remove_from_queue(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Take a comic its owner has not audited off the queue; nothing is deleted and it can be put back."""
    no_store(response)
    return capture_audit_queue.remove_from_queue(db, user["user_id"], submission_id)


@router.post("/{submission_id}/queue/put-back")
@limiter.limit("30/minute")
async def put_back_in_queue(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Return a comic its owner removed from the queue, exactly as it was."""
    no_store(response)
    return capture_audit_queue.put_back_in_queue(db, user["user_id"], submission_id)


@router.post("/{submission_id}/grade-again")
@limiter.limit("10/minute")
async def grade_again(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(get_capture_object_store),
    # The owner confirmed setting aside the comic's audit answers (kept on record, out of truth); 14 Nov 2026.
    replace_audit: bool = Query(False),
):
    """Grade a finished comic again from the photos already kept (a new paid run)."""
    no_store(response)
    return capture_retry.regrade_capture_job(db, store, user["user_id"], submission_id, replace_audit=replace_audit)


@router.get("/{submission_id}/result")
@limiter.limit("60/minute")
async def get_result(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Where the owner's book is, and its locked result once the audit is complete and locked."""
    no_store(response)
    return capture_result.read_result(db, user["user_id"], submission_id)


@router.post("/{submission_id}/result")
@limiter.limit("30/minute")
async def lock_result(
    request: Request, response: Response, submission_id: str,
    user: dict = Depends(get_current_user), db: Session = Depends(get_db),
    store: CaptureObjectStore = Depends(get_capture_object_store),
):
    """Lock a completed audit into a grade, once. Before that it locks nothing and answers like GET."""
    no_store(response)
    return await capture_result.lock_result(db, store, user["user_id"], submission_id)

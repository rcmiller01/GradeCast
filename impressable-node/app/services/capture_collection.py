"""Atomic account collection projection for completed capture reviews."""

import json
import math
from uuid import NAMESPACE_URL, uuid5

from app.models.capture_audit import CaptureAuditCase
from app.models.db_models import CaptureAuditReview, CaptureJob, CaptureSubmission, Collection
from app.services.capture_identity_projection import is_placeholder_title, overlay_identity_snapshot


def _number(value, maximum=None):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 and (maximum is None or number <= maximum) else None


def _item_id(user_id, submission_id):
    return str(uuid5(NAMESPACE_URL, f'comic-grader:owned-capture:{user_id}:{submission_id}'))


def withdraw_capture_grade(db, *, user_id, submission_id, job_id, confirmed=None):
    """Retire just this capture's grade inside the transaction that reopens its audit.

    Pricing and exports use Collection.grade. A separate display-only number keeps
    the prior reading visible without treating it as current, even on old clients.
    Include soft-deleted copies so restoring one cannot revive a stale price.
    """
    key = getattr(confirmed, 'collection_item_id', None) or _item_id(user_id, submission_id)
    owned = db.query(Collection).execution_options(include_deleted=True).filter_by(user_id=user_id).with_for_update()
    item = owned.filter_by(id=key).one_or_none()
    if item is None:
        item = owned.filter_by(job_id=job_id).one_or_none()
    if item is None or item.grade is None or item.grade_source != 'ai_premium':
        return
    extra = dict(item.extra_data or {})
    if extra.get('capture_submission_id') != submission_id:
        return
    if confirmed is not None and extra.get('locked_grade_record_id') not in (None, confirmed.id):
        return
    extra['previous_grade'] = float(item.grade)
    extra.pop('locked_grade_record_id', None)
    extra.pop('grade_locked_at', None)
    item.extra_data = extra
    item.grade = item.grade_source = item.grade_confidence = None
    item.fmv_value = item.fmv_last_updated = None


def sync_completed_capture_collection(db, store, *, submission_id, user_id):
    """Create one owned copy within the caller's transaction; never commits.

    Parent locking serializes completion/backfill and the stable per-capture ID
    preserves separate physical copies of the same issue. Existing user edits
    and disposition are retained on retries. No inference or valuation runs.
    """
    submission = db.query(CaptureSubmission).filter_by(id=submission_id, user_id=user_id).with_for_update().one()
    review = db.query(CaptureAuditReview).filter_by(submission_id=submission_id, user_id=user_id).populate_existing().one()
    if submission.retention_state == 'excluded' or review.state != 'completed':
        raise ValueError('Only active completed reviews can enter the collection')
    job = db.query(CaptureJob).filter_by(submission_id=submission_id, user_id=user_id).order_by(CaptureJob.created_at.desc(), CaptureJob.id.desc()).first()
    if not job or job.id != review.job_id or job.state != 'complete' or not job.result_object_key:
        raise ValueError('Completed review does not match the latest complete job')
    item_id = _item_id(user_id, submission_id)
    item = db.query(Collection).filter(Collection.id == item_id).one_or_none()
    if item is None:
        item = db.query(Collection).filter_by(job_id=job.id).one_or_none()
    if item:
        if item.user_id != user_id:
            raise ValueError('Collection item belongs to a different owner')
        return item
    cases = [CaptureAuditCase.model_validate(c) for c in review.snapshot['cases']]
    front = next(c for c in cases if c.view.value == 'front_flat')
    metadata = front.metadata
    result = overlay_identity_snapshot(json.loads(store.read(job.result_object_key)), submission.identity_snapshot)
    identity = result.get('identity') or {}
    # The owner's correction of what comic this is wins over the saved cases and the reading (alpha M2.7).
    said = submission.identity_correction or {}
    # A saved case can carry a placeholder where it has no name: "Unidentified comic", and "-" for the
    # issue, which the web writes. Neither is a name, so neither hides what the cover was read as.
    case_title = None if is_placeholder_title(front.title) else front.title
    case_issue = None if str(front.issue or '').strip() in ('', '-') else front.issue
    grade = _number(result.get('current_grade'), 10) if result.get('grading_status') == 'final' else None
    item = Collection(
        id=item_id, user_id=user_id, job_id=job.id, state='owned',
        title=said.get('series_name') or case_title or (metadata.series_title if metadata else None) or identity.get('series_name') or 'Unidentified comic',
        issue_number=(said.get('issue_number') or None) if said else (case_issue or (metadata.issue_number if metadata else None) or identity.get('issue_number')),
        publisher=said.get('publisher') if said else ((metadata.publisher if metadata else None) or identity.get('publisher')),
        year=said.get('year') if said else ((metadata.year if metadata else None) or identity.get('year')),
        gcd_issue_id=said.get('gcd_issue_id') if said else (front.gcd_issue_id or identity.get('gcd_issue_id')),
        grade=grade, grade_source='ai_premium' if grade is not None else None,
        grading_state='premium', fmv_value=None, tags=[],   # prices are off for the alpha (M2.8)
        created_at=review.completed_at, updated_at=review.completed_at,
        extra_data={'capture_submission_id':submission_id, 'audit_review_version':review.version,
                    'audit_completed_at':review.completed_at.isoformat(),
                    'source_grading_status':result.get('grading_status'),
                    'source_current_grade':result.get('current_grade')},
    )
    db.add(item)
    db.flush()
    return item

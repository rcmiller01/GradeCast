from __future__ import annotations

from app.services.premium_vlm_worker import _JobTriageProgress


def test_candidate_progress_tracks_distinct_members_and_finishes(monkeypatch) -> None:
    updates = []
    monkeypatch.setattr(
        "app.services.premium_vlm_worker.job_store.update_job",
        lambda job_id, **fields: updates.append((job_id, fields)),
    )
    progress = _JobTriageProgress("job-1", interval_seconds=0)
    progress({"event": "view_started", "view": "front_flat", "candidate_count": 2})
    progress({"event": "candidate_completed", "detection_id": "one"})
    progress({"event": "candidate_resumed", "detection_id": "one"})
    progress({"event": "candidate_completed", "detection_id": "two"})
    progress({"event": "view_completed"})
    assert [fields["triage_candidates_remaining"] for _, fields in updates] == [
        "2", "1", "1", "0", "0"
    ]
    assert all(job_id == "job-1" for job_id, _ in updates)


def test_scheduled_chunks_do_not_reset_whole_view_remaining(monkeypatch) -> None:
    updates = []
    monkeypatch.setattr(
        "app.services.premium_vlm_worker.job_store.update_job",
        lambda job_id, **fields: updates.append(fields),
    )
    progress = _JobTriageProgress("job-1", interval_seconds=0)
    progress({"event": "scheduled_view_started", "view": "back_flat", "candidate_count": 3})
    progress({"event": "view_started", "scheduled_chunk": True,
              "view": "back_flat", "candidate_count": 1})
    progress({"event": "candidate_completed", "detection_id": "one"})
    progress({"event": "view_completed", "scheduled_chunk": True})
    assert updates[-1]["triage_candidates_remaining"] == "2"
    progress({"event": "scheduled_view_completed"})
    assert updates[-1]["triage_candidates_remaining"] == "0"

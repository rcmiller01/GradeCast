from pathlib import Path

from app.core.annotation_store import read_entries
from app.models.grading_session import (
    FinalizeDefect,
    FinalizeRequest,
    FinalizeViewPayload,
)
from app.services.grading_service import finalize_grading_session


def test_finalize_persists_one_row_per_defect(tmp_path: Path) -> None:
    request = FinalizeRequest(
        session_id="sess-1",
        comic_id="demo-001",
        dataset_version="vtest",
        views=[
            FinalizeViewPayload(
                view="front_cover",
                filename="demo/front.jpg",
                defects=[
                    FinalizeDefect(
                        id="d1", type="spine_tick", severity="minor", bbox=[1, 2, 5, 6]
                    ),
                    FinalizeDefect(
                        id="d2", type="corner_blunting", bbox=[10, 10, 30, 45]
                    ),
                ],
            ),
            FinalizeViewPayload(
                view="back_cover",
                filename="demo/back.jpg",
                defects=[],
            ),
        ],
    )

    response = finalize_grading_session(request, root_path=tmp_path)

    assert response.annotations_written == 3

    entries = read_entries(tmp_path)
    assert len(entries) == 3

    recorded_types = [tuple(entry.defect_types) for entry in entries]
    assert ("spine_tick",) in recorded_types
    assert ("corner_blunting",) in recorded_types
    assert () in recorded_types  # clean entry


def test_finalize_without_views_adds_placeholder(tmp_path: Path) -> None:
    request = FinalizeRequest(session_id="sess-2", comic_id="demo-002", views=[])

    response = finalize_grading_session(request, root_path=tmp_path)
    assert response.annotations_written == 1

    entries = read_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0].defect_types == []
    assert entries[0].view == "front_cover"

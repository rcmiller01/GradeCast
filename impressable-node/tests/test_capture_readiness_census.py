from scripts.report_capture_readiness_census import build_census


def test_census_is_aggregate_only_and_never_infers_linker_support():
    result = build_census([
        {
            "submission_id": "private-submission-id",
            "capture_plan": "five_view_acquisition_v1",
            "event_type": "session_started",
            "payload": {"contract_version": "acquisition_event_v1", "facts": {}},
        },
        {
            "submission_id": "private-submission-id",
            "capture_plan": "five_view_acquisition_v1",
            "event_type": "review_accepted",
            "payload": {
                "contract_version": "acquisition_event_v1",
                "slot": "front_flat",
                "facts": {"review_outcome": "ACCEPTED_COMPLETE"},
            },
        },
        {
            "submission_id": "another-private-id",
            "capture_plan": "five_view_acquisition_v1",
            "event_type": "review_rejected",
            "payload": {
                "contract_version": "acquisition_event_v1",
                "slot": "back_angled",
                "facts": {
                    "detector_state": "UNAVAILABLE",
                    "retake_reason": "EDGE_CLIPPED",
                    "correction_id": "/private/should-never-escape.jpg",
                },
            },
        },
        {
            "submission_id": "legacy-id",
            "capture_plan": "raw_premium_v2",
            "event_type": "upload_started",
            "payload": {"arbitrary": "legacy"},
        },
    ])

    assert result["funnel"] == [{
        "capture_plan": "five_view_acquisition_v1",
        "session_started": 1,
        "shutter_completed": 0,
        "review_accepted": 1,
        "review_rejected": 1,
        "required_complete": 0,
        "archive_receipt_verified": 0,
        "archive_receipt_mismatch": 0,
        "submission_complete_queued": 0,
        "upload_retry": 0,
        "upload_terminal_failure": 0,
    }]
    assert result["slot_counts"] == [
        {
            "capture_plan": "five_view_acquisition_v1",
            "slot": "back_angled",
            "event_type": "review_rejected",
            "count": 1,
        },
        {
            "capture_plan": "five_view_acquisition_v1",
            "slot": "front_flat",
            "event_type": "review_accepted",
            "count": 1,
        },
    ]
    assert any(
        row["fact"] == "retake_reason"
        and row["value"] == "EDGE_CLIPPED"
        and row["count"] == 1
        for row in result["fact_distributions"]
    )
    assert any(
        row["fact"] == "correction_id"
        and row["value"] == "MISSING_OR_INVALID"
        for row in result["fact_distributions"]
    )
    assert len(result["linker_scorer_support"]) == 5
    assert all(row["status"] == "WAITING_FOR_DATA" for row in result["linker_scorer_support"])
    assert all(row["scorer_support"] is None for row in result["linker_scorer_support"])
    assert "private-submission-id" not in str(result)
    assert "another-private-id" not in str(result)
    assert "/private/should-never-escape.jpg" not in str(result)

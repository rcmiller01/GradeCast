from app.api import routes_health


def _check(name: str, status: str):
    return routes_health._service(name, status, f"{name} is {status}")


def test_overall_status_reports_ok_when_all_checks_ok():
    checks = [_check("api", "ok"), _check("redis", "ok")]

    assert routes_health._overall_status(checks) == "ok"


def test_overall_status_reports_degraded_before_unhealthy():
    degraded = [_check("api", "ok"), _check("worker", "degraded")]
    unhealthy = degraded + [_check("postgres", "error")]

    assert routes_health._overall_status(degraded) == "degraded"
    assert routes_health._overall_status(unhealthy) == "unhealthy"


def test_configured_buckets_normalizes_and_deduplicates(monkeypatch):
    monkeypatch.setenv("S3_BUCKET", "s3://comic-grader-covers")
    monkeypatch.setenv("S3_CLEAN_REFS_BUCKET", "comic-grader-covers")
    monkeypatch.setenv("ARTIFACT_S3_BUCKET", "comic-grader-artifacts")
    monkeypatch.delenv("S3_EXPORTS_BUCKET", raising=False)
    monkeypatch.setenv("AWS_S3_BUCKET_MODELS", "s3://comic-grader-models/")

    assert routes_health._configured_buckets() == [
        "comic-grader-covers",
        "comic-grader-artifacts",
        "comic-grader-models",
    ]


def test_readiness_response_aggregates_dependency_checks(monkeypatch):
    monkeypatch.setattr(
        routes_health,
        "_check_database",
        lambda name, _env_name: _check(name, "ok"),
    )
    monkeypatch.setattr(routes_health, "_check_redis", lambda: _check("redis", "ok"))
    monkeypatch.setattr(
        routes_health,
        "_check_worker_queue",
        lambda: _check("worker_queue", "degraded"),
    )
    monkeypatch.setattr(
        routes_health,
        "_check_object_storage",
        lambda: _check("object_storage", "ok"),
    )
    monkeypatch.setattr(routes_health.job_store, "queue_mode", lambda: "redis")

    payload = routes_health.get_readiness()

    assert payload["status"] == "degraded"
    assert payload["queue_mode"] == "redis"
    assert [check["name"] for check in payload["checks"]] == [
        "api",
        "postgres",
        "gcd_postgres",
        "redis",
        "worker_queue",
        "object_storage",
    ]


def test_support_snapshot_reports_failed_jobs(monkeypatch):
    monkeypatch.setattr(
        routes_health.job_store,
        "list_recent_jobs",
        lambda limit=50, status_final=None: [
            {
                "job_id": "job-failed",
                "status_final": "FINAL_FAILED",
                "stage_final": "vlm",
                "progress_final": "30",
                "error": "worker failed",
                "comic_title": "Batman",
                "issue_number": "118",
                "pipeline_version": "premium_v1",
                "created_at": "100",
                "updated_at": "200",
            }
        ]
        if status_final == "FINAL_FAILED"
        else [
            {"job_id": "job-ok", "status_final": "FINAL_COMPLETE", "updated_at": "300"},
            {"job_id": "job-failed", "status_final": "FINAL_FAILED", "updated_at": "200"},
        ],
    )
    monkeypatch.setattr(routes_health.job_store, "queue_mode", lambda: "redis")

    payload = routes_health.get_support_snapshot(limit=10)

    assert payload["status"] == "ok"
    assert payload["job_queue_mode"] == "redis"
    assert payload["job_status_counts"] == {
        "FINAL_COMPLETE": 1,
        "FINAL_FAILED": 1,
    }
    assert payload["failed_jobs"][0]["job_id"] == "job-failed"
    assert payload["failed_jobs"][0]["error"] == "worker failed"

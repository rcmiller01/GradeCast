"""wo20260822C tests: premium-jobs migration onto the named slot-plan system.

Covers:
- GOLDEN regression: a legacy session (no declared plan) uploads four slots
  under legacy names in any order and finalizes with front+back only; the
  normalized response payloads must stay byte-identical to pre-change output.
- Legacy-name projection in every response field for undeclared sessions.
- Plan-declared acquisition sessions (five_view_acquisition_v1): all five slots required to
  finalize, canonical names everywhere.
- Unknown plan -> 400 unknown_slot_plan.
- Mixed-vocabulary rejection (422 mixed_slot_vocabulary) ONLY for sessions
  with a declared plan; undeclared sessions accept and alias legacy names.
- audit_single_v1 golden (current single-flat-cover audit flow preserved).
- WIDENED GREP GUARD: routes_premium_jobs.py must contain NO hardcoded
  slot collection (any set/list/dict-value literal containing >= 2 known
  slot-name strings). LEGACY_SLOT_ALIASES is the one sanctioned translation
  point and is exempt.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from app.api import routes_premium_jobs
from app.core import slot_plans
from app.services import job_store

USER = "user-gold"

ROUTES_FILE = Path(routes_premium_jobs.__file__)

GOLDEN_LEGACY = Path(__file__).parent / "fixtures" / "golden_premium_jobs_legacy_session.json"
GOLDEN_AUDIT = Path(__file__).parent / "fixtures" / "golden_premium_jobs_audit_single.json"

CANNED_RESULT = {
    "metadata": {"comic_title": "Golden Comic", "issue_number": "1"},
    "accepted_defects": [],
    "notes": [],
    "review_required": False,
    "grade_report": {"current_grade": "9.2"},
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Fresh in-memory job store + deterministic result loading per test."""
    monkeypatch.setattr(job_store, "_get_redis", lambda: None)
    monkeypatch.setattr(job_store, "_mem_store", {})
    monkeypatch.setattr(
        routes_premium_jobs.job_store,
        "_mem_store",
        job_store._mem_store,
        raising=False,
    )
    yield


def _patch_load_result(monkeypatch):
    def fake_load_result(user_id, job_id):
        return json.loads(json.dumps(CANNED_RESULT))

    monkeypatch.setattr(routes_premium_jobs.s3_client, "load_result", fake_load_result)


def _normalize(payload):
    """Mask volatile numbers (epochs, timestamps embedded in keys/URLs) and
    the dynamic test-server port (TestClient binds a random free port per
    session; the golden must not depend on it).

    Large ints (epoch seconds) become the sentinel string "<NUM>"; both golden
    capture and verification run through this, so the comparison is stable.
    """
    if isinstance(payload, dict):
        return {key: _normalize(value) for key, value in payload.items()}
    if isinstance(payload, list):
        return [_normalize(item) for item in payload]
    if isinstance(payload, bool) or payload is None:
        return payload
    if isinstance(payload, int):
        return "<NUM>" if abs(payload) >= 100000 else payload
    if isinstance(payload, str):
        payload = re.sub(r"http://127\.0\.0\.1:\d+", "http://127.0.0.1:<PORT>", payload)
        return re.sub(r"\d{6,}", "<NUM>", payload)
    return payload


def _user():
    return {"user_id": USER}


def _run_legacy_session_flow(monkeypatch, job_id="golden-job"):
    """Exercise presign -> finalize(front+back only) -> status -> history.

    Uses ONLY legacy slot names and no declared plan: this is exactly what an
    existing client does today, and the golden payload freezes that shape.
    """
    _patch_load_result(monkeypatch)

    presign = asyncio.run(
        routes_premium_jobs.presign_uploads(
            routes_premium_jobs.PresignRequest(
                job_id=job_id,
                comic_title="Golden Comic",
                issue_number="1",
                # deliberately not the canonical order
                slots=["centerfold", "angled_front", "back_cover", "front_cover"],
            ),
            user=_user(),
            x_user_id=None,
        )
    ).model_dump()
    # Mirror response_model_exclude_none=True on the route: an undeclared
    # session omits slot_plan from the wire payload entirely.
    if presign.get("slot_plan") is None:
        presign.pop("slot_plan", None)

    image_keys = {
        "front_cover": presign["presigned_urls"]["front_cover"]["s3_key"],
        "back_cover": presign["presigned_urls"]["back_cover"]["s3_key"],
    }
    finalize = asyncio.run(
        routes_premium_jobs.finalize_job(
            routes_premium_jobs.FinalizeRequest(
                job_id=job_id,
                comic_title="Golden Comic",
                issue_number="1",
                image_s3_keys=image_keys,
                quality_acknowledgments={"front_cover": True},
            ),
            BackgroundTasks(),
            user=_user(),
            x_user_id=None,
        )
    ).model_dump()

    # Simulate the worker reaching completion (the background task itself is
    # intentionally never executed here).
    job_store.update_job(
        job_id,
        status_final=job_store.FinalStatus.FINAL_COMPLETE,
        stage_final="complete",
        progress_final="100",
    )
    status = asyncio.run(
        routes_premium_jobs.get_job_status(job_id, user=_user(), x_user_id=None)
    ).model_dump()

    history = asyncio.run(
        routes_premium_jobs.get_job_import_history(
            limit=100,
            include_dev_all_users=False,
            user=_user(),
            x_user_id=None,
        )
    ).model_dump()

    payload = {
        "presign": presign,
        "finalize": finalize,
        "status": status,
        "history": history,
    }

    job_record = job_store.get_job(job_id) or {}
    payload["internal"] = {
        # One source of truth: storage is canonical even for legacy sessions.
        "stored_slot_names": sorted(json.loads(job_record.get("image_s3_keys_json") or "{}")),
        "slot_plan_field_present": "slot_plan" in job_record,
    }
    return _normalize(payload)


def _compare_golden(path: Path, payload: dict, request) -> None:
    update = request.config.getoption("--update-golden", default=False)
    rendered = json.dumps(payload, indent=2, sort_keys=True)
    if update or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered + "\n")
        if update:
            pytest.skip(f"Golden updated: {path.name}")
        return
    expected = json.loads(path.read_text())
    assert payload == expected, (
        f"Golden mismatch against {path.name}:\n"
        f"expected={json.dumps(expected, sort_keys=True)[:2000]}\n"
        f"actual={json.dumps(payload, sort_keys=True)[:2000]}"
    )


def _finalize_request(image_keys, job_mode="premium_grade", slot_plan=None,
                      job_id=None):
    return routes_premium_jobs.FinalizeRequest(
        job_id=job_id or ("mixed-job" if job_mode == "premium_grade" else "audit-job"),
        comic_title="T",
        issue_number="1",
        image_s3_keys=image_keys,
        job_mode=job_mode,
        slot_plan=slot_plan,
    )


# ---------------------------------------------------------------------------
# Golden regressions
# ---------------------------------------------------------------------------


class TestGoldens:
    def test_legacy_session_golden_regression(self, monkeypatch, request):
        """Legacy session: 4 legacy-named uploads any order, front+back
        finalize, response shape identical to pre-change behavior."""
        payload = _run_legacy_session_flow(monkeypatch)

        # Storage internals are NOT part of the client-visible golden (they
        # intentionally move to canonical ids); assert the migration contract.
        internal = payload.pop("internal")
        assert internal["slot_plan_field_present"] is False

        _compare_golden(GOLDEN_LEGACY, payload, request)

    def test_audit_single_golden(self, monkeypatch, request):
        """audit_single flow keeps its single-flat-cover semantics."""
        _patch_load_result(monkeypatch)
        job_id = "golden-audit"
        key = f"uploads/{USER}/{job_id}/title__back_cover__1700000000.jpg"
        finalize = asyncio.run(
            routes_premium_jobs.finalize_job(
                routes_premium_jobs.FinalizeRequest(
                    job_id=job_id,
                    comic_title="Audit Comic",
                    issue_number="7",
                    image_s3_keys={"back_cover": key},
                    job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
                ),
                BackgroundTasks(),
                user=_user(),
                x_user_id=None,
            )
        ).model_dump()
        job_store.update_job(
            job_id,
            status_final=job_store.FinalStatus.FINAL_COMPLETE,
            stage_final="complete",
            progress_final="100",
        )
        status = asyncio.run(
            routes_premium_jobs.get_job_status(job_id, user=_user(), x_user_id=None)
        ).model_dump()
        payload = _normalize({"finalize": finalize, "status": status})
        _compare_golden(GOLDEN_AUDIT, payload, request)


# ---------------------------------------------------------------------------
# Vocabulary / compatibility
# ---------------------------------------------------------------------------


class TestVocabulary:
    def test_alias_map_shape(self):
        assert routes_premium_jobs.LEGACY_SLOT_ALIASES == {
            "front_cover": "front_flat",
            "back_cover": "back_flat",
            "angled_front": "front_angled",
        }

    def test_legacy_session_responses_use_legacy_names_everywhere(
        self, monkeypatch
    ):
        _patch_load_result(monkeypatch)
        presign = asyncio.run(
            routes_premium_jobs.presign_uploads(
                routes_premium_jobs.PresignRequest(
                    job_id="legacy-names",
                    comic_title="C",
                    issue_number="1",
                ),
                user=_user(),
                x_user_id=None,
            )
        )
        # Default presign still offers exactly today's four legacy slots.
        assert sorted(presign.presigned_urls) == [
            "angled_front", "back_cover", "centerfold", "front_cover",
        ]
        assert presign.required_slots == [
            "front_cover", "back_cover", "angled_front", "centerfold",
        ]

    def test_undeclared_session_accepts_mixed_vocabulary_and_aliases(
        self, monkeypatch
    ):
        _patch_load_result(monkeypatch)
        resp = asyncio.run(
            routes_premium_jobs.finalize_job(
                _finalize_request(
                    {
                        # mixed on purpose: legacy + canonical across slots
                        "front_cover": f"uploads/{USER}/mixed-job/f__front_cover__100.jpg",
                        "back_flat": f"uploads/{USER}/mixed-job/f__back_flat__100.jpg",
                    },
                ),
                BackgroundTasks(),
                user=_user(),
                x_user_id=None,
            )
        )
        assert resp.status == job_store.FinalStatus.SYNC_SUBMITTED
        stored = json.loads(
            (job_store.get_job("mixed-job") or {}).get("image_s3_keys_json") or "{}"
        )
        # Canonical-only storage (no dual write)...
        assert sorted(stored) == ["back_flat", "front_flat"]
        # ...but responses project back to legacy for undeclared sessions.
        status = asyncio.run(
            routes_premium_jobs.get_job_status("mixed-job", user=_user(), x_user_id=None)
        )
        assert sorted(status.image_s3_keys) == ["back_cover", "front_cover"]

    def test_get_job_image_accepts_both_vocabularies(self, monkeypatch):
        payload = b"bytes"
        image_key = f"uploads/{USER}/img-job/t__front_flat__100.jpg"
        job_store._mem_store["job:img-job"] = {
            "job_id": "img-job",
            "user_id": USER,
            "image_s3_keys_json": json.dumps({"front_flat": image_key}),
        }

        def fake_loader(key):
            assert key == image_key
            return payload

        monkeypatch.setattr(
            routes_premium_jobs,
            "_load_job_image_bytes",
            fake_loader,
        )

        resp = asyncio.run(
            routes_premium_jobs.get_job_image(
                "img-job",
                "front_cover",  # legacy name
                include_dev_all_users=False,
                user=_user(),
                x_user_id=None,
            )
        )
        assert resp.body == payload


# ---------------------------------------------------------------------------
# Plan-declared sessions
# ---------------------------------------------------------------------------


class TestPlanDeclaredSessions:
    @pytest.fixture()
    def client(self):
        from app.main import app

        return TestClient(app)

    def test_five_view_acquisition_requires_all_five_and_returns_canonical(
        self, monkeypatch
    ):
        _patch_load_result(monkeypatch)
        job_id = "five-view-job"
        presign = asyncio.run(
            routes_premium_jobs.presign_uploads(
                routes_premium_jobs.PresignRequest(
                    job_id=job_id,
                    comic_title="R",
                    issue_number="2",
                    slot_plan="five_view_acquisition_v1",
                ),
                user=_user(),
                x_user_id=None,
            )
        )
        assert sorted(presign.presigned_urls) == [
            "back_angled", "back_flat", "centerfold", "front_angled", "front_flat",
        ]
        assert presign.required_slots == [
            "front_flat", "front_angled", "back_flat", "back_angled", "centerfold",
        ]
        keys = {
            slot: info.s3_key for slot, info in presign.presigned_urls.items()
        }

        # Four of five is NOT enough under the dedicated acquisition plan.
        partial = {k: v for k, v in keys.items() if k != "centerfold"}
        with pytest.raises(Exception) as missing:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    _finalize_request(
                        partial,
                        slot_plan="five_view_acquisition_v1",
                        job_id=job_id,
                    ),
                    BackgroundTasks(),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert getattr(missing.value, "status_code", None) == 400
        assert "Missing required cover image slots" in str(missing.value.detail)
        assert "centerfold" in str(missing.value.detail)

        # All five finalizes fine and echoes CANONICAL names back.
        resp = asyncio.run(
            routes_premium_jobs.finalize_job(
                _finalize_request(
                    keys,
                    slot_plan="five_view_acquisition_v1",
                    job_id=job_id,
                ),
                BackgroundTasks(),
                user=_user(),
                x_user_id=None,
            )
        )
        assert resp.status == job_store.FinalStatus.SYNC_SUBMITTED
        job_store.update_job(
            job_id,
            status_final=job_store.FinalStatus.FINAL_COMPLETE,
            stage_final="complete",
            progress_final="100",
        )
        status = asyncio.run(
            routes_premium_jobs.get_job_status(job_id, user=_user(), x_user_id=None)
        )
        assert sorted(status.image_s3_keys) == [
            "back_angled", "back_flat", "centerfold", "front_angled", "front_flat",
        ]
        record = job_store.get_job(job_id) or {}
        assert record.get("slot_plan") == "five_view_acquisition_v1"

    def test_unknown_plan_rejected_with_unknown_slot_plan(self, monkeypatch):
        with pytest.raises(Exception) as bad:
            asyncio.run(
                routes_premium_jobs.presign_uploads(
                    routes_premium_jobs.PresignRequest(
                        job_id="noplan",
                        comic_title="C",
                        issue_number="1",
                        slot_plan="not_a_plan",
                    ),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert bad.value.status_code == 400
        assert bad.value.detail["code"] == "unknown_slot_plan"

        with pytest.raises(Exception) as bad_finalize:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    _finalize_request(
                        {
                            "front_flat": f"uploads/{USER}/nf/n__front_flat__1.jpg",
                            "back_flat": f"uploads/{USER}/nf/n__back_flat__1.jpg",
                        },
                        slot_plan="not_a_plan",
                    ),
                    BackgroundTasks(),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert bad_finalize.value.status_code == 400
        assert bad_finalize.value.detail["code"] == "unknown_slot_plan"

    def test_mixed_vocabulary_rejected_only_for_declared_sessions(self, monkeypatch):
        # Declared session: ANY legacy name is rejected 422.
        with pytest.raises(Exception) as mixed:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    _finalize_request(
                        {
                            "front_flat": f"uploads/{USER}/mx/m__front_flat__1.jpg",
                            "front_cover": f"uploads/{USER}/mx/m__front_cover__1.jpg",
                            "back_flat": f"uploads/{USER}/mx/m__back_flat__1.jpg",
                        },
                        slot_plan="raw_premium_v2",
                    ),
                    BackgroundTasks(),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert mixed.value.status_code == 422
        assert mixed.value.detail["code"] == "mixed_slot_vocabulary"

        # Undeclared session mixing is accepted (aliased) - covered above.

    def test_conflicting_redeclaration_rejected_409(self, monkeypatch):
        _patch_load_result(monkeypatch)
        asyncio.run(
            routes_premium_jobs.presign_uploads(
                routes_premium_jobs.PresignRequest(
                    job_id="conflict-job",
                    comic_title="C",
                    issue_number="1",
                    slot_plan="web_import_v1",
                ),
                user=_user(),
                x_user_id=None,
            )
        )
        with pytest.raises(Exception) as conflict:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    _finalize_request(
                        {
                            "front_flat": f"uploads/{USER}/conflict-job/c__front_flat__1.jpg",
                            "back_flat": f"uploads/{USER}/conflict-job/c__back_flat__1.jpg",
                        },
                        slot_plan="slab_v1",
                        job_id="conflict-job",
                    ),
                    BackgroundTasks(),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert conflict.value.status_code == 409
        assert conflict.value.detail["code"] == "conflict_slot_plan"

    def test_audit_single_rejects_non_audit_plan_declaration(self, monkeypatch):
        with pytest.raises(Exception) as bad:
            asyncio.run(
                routes_premium_jobs.finalize_job(
                    _finalize_request(
                        {"front_flat": f"uploads/{USER}/ab/a__front_flat__1.jpg"},
                        job_mode=routes_premium_jobs.AUDIT_SINGLE_JOB_MODE,
                        slot_plan="raw_premium_v2",
                    ),
                    BackgroundTasks(),
                    user=_user(),
                    x_user_id=None,
                )
            )
        assert bad.value.status_code == 400


# ---------------------------------------------------------------------------
# Widened grep guard (wo20260822C finding 7)
# ---------------------------------------------------------------------------

KNOWN_SLOT_NAMES = {
    # canonical ViewSlot ids
    "front_flat", "back_flat", "front_angled", "back_angled", "centerfold",
    "spine",
    # legacy vocabulary
    "front_cover", "back_cover", "angled_front",
}

_BRACKET_LITERAL = re.compile(r"[\{\[]([^\[\]{}]*)[\}\]]")
_QUOTED_TOKEN = re.compile(r"""['"]([A-Za-z0-9_]+)['"]""")
_DICT_KEY = re.compile(r"""['"][A-Za-z0-9_]+['"]\s*:""")


def _code_only(source: str) -> str:
    """Strip docstrings and comments so prose can't trip the scanner."""
    source = re.sub(r'""".*?"""', '""', source, flags=re.S)
    source = re.sub(r"'''.*?'''", "''", source, flags=re.S)
    source = re.sub(r"#[^\n]*", "", source)
    return source


def _hardcoded_slot_collections(source: str):
    """Return [(names, snippet)] for bracket literals holding >= 2 known slot
    names. Dict KEYS are ignored (they are labels, not collections); the
    LEGACY_SLOT_ALIASES map is the sanctioned translation point and exempt.
    """
    code = _code_only(source)
    flagged = []
    for match in _BRACKET_LITERAL.finditer(code):
        body = match.group(1)
        prefix = code[max(0, match.start() - 120):match.start()]
        if "LEGACY_SLOT_ALIASES" in prefix:
            continue
        values_only = _DICT_KEY.sub('""', body)
        names = {n for n in _QUOTED_TOKEN.findall(values_only) if n in KNOWN_SLOT_NAMES}
        if len(names) >= 2:
            flagged.append((sorted(names), body.strip()[:100]))
    return flagged


class TestWidenedGrepGuard:
    def test_no_hardcoded_slot_collections_in_routes_premium_jobs(self):
        source = ROUTES_FILE.read_text(encoding="utf-8")
        flagged = _hardcoded_slot_collections(source)
        assert not flagged, (
            "Hardcoded slot collections found in routes_premium_jobs.py "
            "(slot semantics must come from app/core/slot_plans.py / the "
            "LEGACY_SLOT_ALIASES map): "
            + "; ".join(f"{names} -> {snippet!r}" for names, snippet in flagged)
        )

    def test_guard_catches_reintroduced_literals(self):
        offender = (
            'x = ["front_cover", "back_cover"]\n'
            'y = {"front_flat", "back_flat"}\n'
        )
        assert len(_hardcoded_slot_collections(offender)) == 2
        # Single names and dict-key usage are allowed.
        assert not _hardcoded_slot_collections(
            'z = keys.get("front_cover")\nPLAN = "legacy_premium_v1"\n'
        )

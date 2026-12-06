"""Two real accounts with real data, for the isolation tests (alpha plan M1.4).

``build_world`` gives the real app in strict mode on SQLite with two ordinary accounts, Alice and Bob,
each holding real tokens (signed and verified by ``local_auth_service``, no auth stubs) and real data
made through the API: captured books in every state, photos, jobs, a saved review, collection items,
a deleted item and a stored model key. The grading worker's side (a delivered result, a failed job)
is played by calling the ingester directly, as the worker would.

Nothing here asserts anything about isolation; ``test_two_account_isolation.py`` does.
"""
import hashlib
import io
import json
import os
import time
from types import SimpleNamespace
from uuid import uuid4

import bcrypt
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import JSON, create_engine
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models
from app.models.premium import PremiumGradeResult

try:
    from pgvector.sqlalchemy import Vector

    @compiles(Vector, "sqlite")
    def _vector_as_blob(_type, _compiler, **_kw):
        return "BLOB"
except ImportError:  # pragma: no cover
    pass


@compiles(ARRAY, "sqlite")
def _array_as_text(_type, _compiler, **_kw):
    return "TEXT"


STRICT_ENV = {
    "BETA_AUTH_STRICT": "true", "AUTH_PROVIDER": "local", "JWT_SECRET_KEY": "test-secret-with-at-least-32-bytes",
    "OPERATOR_USER_IDS": "the-owner", "COLLECTION_SYNC_DEFAULT": "full", "CAPTURE_MIN_FREE_BYTES": "0",
    # The limits have their own tests; keep them out of the way here.
    "HOSTED_FIRST_RUN_BOOKS": "100", "HOSTED_MAX_IN_FLIGHT_JOBS": "50", "HOSTED_DAILY_JOB_CAP": "1000",
}
CLEARED_ENV = ("APP_ENV", "ENVIRONMENT", "ENV", "ALLOW_DEV_AUTH_FALLBACKS", "ALLOW_X_USER_ID_AUTH", "DEALER_USER_IDS",
               "DATABASE_URL", "CAPTURE_DURABLE_EXECUTION_PROTOCOL_ENABLED", "CAPTURE_SYNC_TOKEN")


def jpeg(color):
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(output, format="JPEG", quality=90)
    return output.getvalue()


_PHOTOS = {}


def photos_for(name):
    """Four photos for one account. Each account's are different bytes, so a photo that crosses
    accounts is recognisable."""
    if name not in _PHOTOS:
        red, green, blue = hashlib.sha256(name.encode()).digest()[:3]
        _PHOTOS[name] = {kind: jpeg(((red + step) % 256, (green + 2 * step) % 256, (blue + 3 * step) % 256))
                         for step, kind in enumerate(("front_flat", "back_flat", "blurred", "retake"), start=1)}
    return _PHOTOS[name]


LEGAL_VERSIONS = {"terms": "test-terms-1", "privacy": "test-privacy-1"}


def write_legal_documents(folder, status="final", versions=LEGAL_VERSIONS):
    """The terms and the privacy notice as the app reads them: a small header, a blank line, the text."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, title in (("terms", "Terms of Use"), ("privacy", "Privacy Notice")):
        (folder / f"{name}.md").write_text(
            f"Title: {title}\nVersion: {versions[name]}\nStatus: {status}\n\n# {title}\n\nThe {name} text for tests.\n")
    return folder


KEY_TAILS = {"alice": "QXAL", "bob": "QXBO"}    # the stored key's visible ending, different per account


class World:
    """The app, its database and store, and what each account owns (``world.alice.book`` and so on)."""

    def __init__(self, client, factory, store, engine):
        self.client, self.factory, self.store, self.engine = client, factory, store, engine
        self.blurred = set()
        self.outbox = []            # every email the app sent: namespaces with to, subject, html
        self.legal = dict(LEGAL_VERSIONS)   # the versions of the terms and the privacy notice in force
        self.alice = self.bob = self.owner = None

    def call(self, who, method, path, **kwargs):
        headers = dict(kwargs.pop("headers", None) or {})
        if who is not None:
            headers.setdefault("Authorization", f"Bearer {who.token}")
        return self.client.request(method, path, headers=headers, **kwargs)

    def sign_in_again(self, who):
        """New tokens for an account whose sessions were ended (signing out everywhere ends them all)."""
        from app.services import local_auth_service

        user = local_auth_service.get_user_by_sub(who.sub)
        who.refresh = local_auth_service.create_refresh_token()
        local_auth_service.store_refresh_token(user.id, who.refresh, device_id=f"{who.name}-phone")
        who.token = local_auth_service.create_access_token(user.sub, user.email, int(user.token_version or 0))
        who.secrets.append(who.refresh)

    def ok(self, who, method, path, **kwargs):
        response = self.call(who, method, path, **kwargs)
        assert response.status_code < 300, (method, path, response.status_code, response.text[:400])
        return response

    # --- what the phone or the web app does -------------------------------------------------

    def upload(self, who, submission_id, slot, data, asset_name=None, **form):
        return self.call(who, "PUT", f"/capture-submissions/{submission_id}/slots/{slot}",
                         data={"client_asset_id": asset_name or f"{slot}-{uuid4().hex[:8]}", **form},
                         files={"file": ("capture.jpg", data, "image/jpeg")})

    def new_book(self, who, name, front="front_flat", slots=("front_flat", "back_flat")):
        """A capture with its photos uploaded, not yet submitted. Returns (submission_id, {slot: asset_id})."""
        sid = self.ok(who, "POST", "/capture-submissions", json={"client_submission_id": name}).json()["submission_id"]
        assets = {}
        for slot in slots:
            data = photos_for(who.name)[front if slot == "front_flat" else slot]
            assets[slot] = self.upload(who, sid, slot, data).json()["asset_id"]
        return sid, assets

    def submit(self, who, submission_id):
        return self.ok(who, "POST", f"/capture-submissions/{submission_id}/complete").json()["job_id"]

    # --- one of each kind of thing an account can own -----------------------------------------

    def remember(self, who, *words):
        who.secrets.extend(str(word) for word in words if word)

    def book(self, who, name, kind="ready"):
        """A captured book as ``kind``: draft, ready, graded, failed, blurred or retaking.
        Returns a namespace with ``id``, ``assets`` and, where there is one, ``job`` and ``plan``."""
        blurred = kind in ("blurred", "retaking")
        sid, assets = self.new_book(who, name, front="blurred" if blurred else "front_flat",
                                    slots=("front_flat",) if kind == "draft" else ("front_flat", "back_flat"))
        made = SimpleNamespace(id=sid, assets=assets, job=None, plan=None, name=name)
        self.remember(who, sid, name, *assets.values())
        if kind in ("draft", "ready"):
            return made
        made.job = self.submit(who, sid)
        self.remember(who, made.job)
        if kind == "graded":
            self.deliver(made.job, comic=f"{who.name.upper()}-ONLY graded comic")
        elif kind == "failed":
            self.fail(made.job, {"code": "pipeline_error", "message": "model timed out", "retryable": True})
        else:
            self.fail_for_blur(made.job, assets["front_flat"])
        if kind == "retaking":
            made.plan = self.ok(who, "POST", f"/capture-submissions/{sid}/retake-plan:begin",
                                json={"source_job_id": made.job}).json()
            retake = self.upload(who, sid, "front_flat", photos_for(who.name)["retake"],
                                 retake_plan_id=made.plan["plan_id"]).json()
            self.remember(who, made.plan["plan_id"], made.plan["plan_hash"], retake["asset_id"])
        return made

    def review_body(self, who, submission_id):
        """A valid review save for a graded book, built from the review the server hands out."""
        review = self.ok(who, "GET", f"/capture-submissions/{submission_id}/review").json()
        return {"version": review["version"], "job_id": review["job_id"], "mutation_id": str(uuid4()),
                "cases": review["cases"], "selected_case_id": review["cases"][-1]["id"]}

    def removed_from_queue(self, who, name):
        """A fresh graded book its owner took off the queue (to test putting it back)."""
        book = self.book(who, name, kind="graded")
        self.ok(who, "POST", f"/capture-submissions/{book.id}/queue/remove")
        return book

    def completed_review(self, who, name):
        """A fresh graded book whose audit its owner saved and finished (to test reopening it)."""
        book = self.book(who, name, kind="graded")
        self.ok(who, "PUT", f"/capture-submissions/{book.id}/review", json=self.review_body(who, book.id))
        with self.factory() as session:
            record = session.query(db_models.CaptureAuditReview).filter_by(submission_id=book.id).one()
            record.state = "completed"
            session.commit()
        return book

    def graded_result(self, who, name):
        """A fresh book whose finished audit is locked into a grade (to test locking it in)."""
        book = self.completed_review(who, name)
        with self.factory() as session:
            record = session.query(db_models.PremiumGradeRecord).filter_by(submission_id=book.id, status="draft").one()
            record.status = "confirmed"
            session.commit()
        return book

    def item(self, who, title, **fields):
        """A collection item. The title is prefixed so it is recognisable as this account's."""
        item_id = self.ok(who, "POST", "/api/collection/", json={
            "title": f"{who.name.upper()}-ONLY {title}", "issue_number": "1", **fields}).json()["item"]["id"]
        self.remember(who, item_id)
        return item_id

    def deleted_item(self, who, title):
        item_id = self.item(who, title)
        self.ok(who, "POST", "/api/collection/delete", json={"ids": [item_id]})
        return item_id

    # --- what the grading worker does -------------------------------------------------------

    def deliver(self, job_id, comic):
        from app.services.capture_result_ingester import ingest_capture_result

        body = json.dumps(PremiumGradeResult(comic_id=comic, current_grade="8.5", potential_grade="9.0",
                                             grade_confidence=0.9).model_dump(mode="json"), sort_keys=True).encode()
        digest = hashlib.sha256(body).hexdigest()
        with self.factory() as db:      # beside the job's manifest, as the worker does
            folder = db.get(db_models.CaptureJob, job_id).manifest_object_key.rsplit("/", 1)[0]
        key = f"{folder}/result-{digest}.json"
        handle, path = self.store.staging_file()
        with handle:
            handle.write(body)
        self.store.put_immutable(path, key, digest, len(body), "application/json")
        path.unlink(missing_ok=True)
        with self.factory() as db:
            assert ingest_capture_result(db, self.store, job_id, key, digest, attempt_count=1)

    def fail(self, job_id, failure):
        from app.services.capture_result_ingester import ingest_capture_failure

        with self.factory() as db:
            assert ingest_capture_failure(db, {
                "job_id": job_id, "state": "failed", "error_class": "CaptureError", "attempt_count": "1",
                "failed_at": str(time.time()), "failure_json": json.dumps(failure)})

    def fail_for_blur(self, job_id, front_asset_id):
        with self.factory() as db:
            sha = db.get(db_models.CaptureAsset, front_asset_id).sha256
        self.blurred.add(sha)
        self.fail(job_id, {
            "code": "input_quality", "message": "front flat: blur", "retryable": False, "can_acknowledge": False,
            "issues": [{"slot": "front_flat", "sha256": sha, "quality_gate": {
                "overall_score": 1, "passed": False, "verdict": "block", "allowed": False,
                "checked_at": "2026-09-07T00:00:00Z", "policy_version": "gate-v-test",
                "issues": [{"issue": "blur", "severity": "severe", "score": 1}]}}]})

    def current_issues(self, _store, manifest):
        """Stands in for the photo quality gate: a photo is blocked if this world marked it blurred."""
        return [SimpleNamespace(slot=asset["slot"], sha256=asset["sha256"], quality_gate=SimpleNamespace(
                    verdict="block", policy_version="gate-v-test", failing_checks=[SimpleNamespace(issue="blur")]))
                for asset in manifest["assets"] if asset["sha256"] in self.blurred]


def _account(world, name):
    from app.services import local_auth_service

    user = local_auth_service.create_user(f"{name}@example.com", "correct horse", username=name)
    with world.factory() as db:      # as if the account had followed its email verification link
        row = db.get(db_models.User, user.id)
        row.account_status, row.email_verified, row.enabled = "CONFIRMED", True, True
        db.commit()
    user = local_auth_service.get_user_by_sub(user.sub)
    refresh = local_auth_service.create_refresh_token()
    local_auth_service.store_refresh_token(user.id, refresh, device_id=f"{name}-phone")
    token = local_auth_service.create_access_token(user.sub, user.email, getattr(user, "token_version", 0) or 0)
    return SimpleNamespace(name=name, sub=user.sub, db_id=user.id, email=user.email, token=token, refresh=refresh,
                           secrets=[user.sub, user.email, refresh, f"{name.upper()}-ONLY"])


def stock(world, who):
    """Give one account a full set of data. Everything goes through the API as that account."""
    name = who.name
    who.graded = world.book(who, f"{name}-graded-book", "graded")
    world.ok(who, "PUT", f"/capture-submissions/{who.graded.id}/review", json=world.review_body(who, who.graded.id))
    who.draft = world.book(who, f"{name}-draft-book", "draft")
    world.ok(who, "POST", f"/capture-submissions/{who.draft.id}/events:batch", json={"events": [
        {"event_id": f"{name}-event-1", "sequence": 0, "event_type": "capture_started", "payload": {}}]})
    who.ready = world.book(who, f"{name}-ready-book", "ready")
    who.blurred = world.book(who, f"{name}-blurred-book", "blurred")
    who.failed = world.book(who, f"{name}-failed-book", "failed")
    who.retaking = world.book(who, f"{name}-retaking-book", "retaking")
    who.owned = world.item(who, "Detective Comics", notes=f"{name}-private-note")
    who.wanted = world.item(who, "Action Comics", state="wishlist")
    who.deleted = world.deleted_item(who, "Deleted Comic")
    tail = KEY_TAILS.get(name, "QX" + name[:2].upper())
    who.key = "sk-or-v1-" + "synthetic-test-only-" * 3 + tail
    world.ok(who, "PUT", "/account-settings/openrouter", json={"key": who.key})
    world.remember(who, who.key, tail, f"{name}-private-note", f"{name}-event-1")


def _engine(monkeypatch):
    """SQLite in memory, or the disposable local PostgreSQL named by TWO_ACCOUNT_TEST_DATABASE_URL
    (a database called ``two_account_test_*``; every table in it is dropped first). PostgreSQL
    enforces foreign keys and keeps time zones, which SQLite does not."""
    url = os.getenv("TWO_ACCOUNT_TEST_DATABASE_URL")
    collection = db_models.Collection.__table__.c
    if not url:
        monkeypatch.setattr(collection.tags, "type", JSON())
        monkeypatch.setattr(collection.cover_embedding, "type", JSON())
        return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    from sqlalchemy.engine import make_url

    target = make_url(url)
    if target.host not in {"localhost", "127.0.0.1"} or not (target.database or "").startswith("two_account_test_"):
        raise RuntimeError("refusing any database outside the disposable local two_account_test_* scope")
    monkeypatch.setattr(collection.cover_embedding, "type", JSON())      # a plain PostgreSQL has no pgvector
    engine = create_engine(target, pool_size=10, max_overflow=0)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    return engine


def build_world(tmp_path, monkeypatch) -> World:
    from app.core.limiter import limiter
    from app.main import app
    from app.services import capture_object_store, capture_retake, email_service, job_store, local_auth_service, usage_service
    from app.services.capture_object_store import LocalCaptureObjectStore

    for key in CLEARED_ENV:
        monkeypatch.delenv(key, raising=False)
    for key, value in STRICT_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("LEGAL_DOCUMENTS_DIR", str(write_legal_documents(tmp_path / "legal")))

    engine = _engine(monkeypatch)
    db_models.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", factory)

    store = LocalCaptureObjectStore(tmp_path / "archive")
    monkeypatch.setattr(capture_object_store, "_capture_store", store)
    monkeypatch.setattr(job_store, "dispatch_capture_job",
                        lambda *args, **kwargs: job_store.CaptureDispatchReceipt("enqueued", "1-0"))
    monkeypatch.setattr(job_store, "get_job", lambda job_id: {})
    monkeypatch.setattr(limiter, "enabled", False)
    # The usage counters are a JSON file beside the code; keep test accounts out of the real one.
    monkeypatch.setattr(usage_service, "_usage_service", usage_service.UsageService(storage_path=tmp_path / "usage.json"))
    monkeypatch.setattr(local_auth_service, "hash_password",        # real bcrypt at its lowest cost: full cost is slow
                        lambda password: bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode())

    world = World(TestClient(app, raise_server_exceptions=False), factory, store, engine)
    monkeypatch.setattr(capture_retake, "get_upload_quality_gate", lambda: SimpleNamespace(policy_version="gate-v-test"))
    monkeypatch.setattr(capture_retake, "inspect_capture_quality", lambda *_: {})
    monkeypatch.setattr(capture_retake, "_current_issues", world.current_issues)
    async def keep(to_email, subject, html_body, text_body=None):
        world.outbox.append(SimpleNamespace(to=to_email, subject=subject, html=html_body, text=text_body))
        return True

    monkeypatch.setattr(email_service, "send_email", keep)
    world.alice, world.bob, world.owner = _account(world, "alice"), _account(world, "bob"), _account(world, "owner")
    monkeypatch.setenv("OPERATOR_USER_IDS", world.owner.sub)      # the owner is the one operator
    for who in (world.alice, world.bob):
        stock(world, who)
    return world

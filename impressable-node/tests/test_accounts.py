"""Accounts for people other than the owner (alpha plan M1.5, docs/PLAN_20261110_alpha_and_open_source.md).

"A new person can join with a code, recover a password, sign out and delete their account without
your help." Every test drives the real app in strict mode through its API (``two_account_world.py``),
with the app's emails captured instead of sent.

- **Join.** In strict mode sign-up needs an invite code that an operator issued. A code works once,
  can expire and can be revoked, and is stored only as a hash. A new account cannot sign in until it
  has followed the link in its email.
- **Recover.** A reset link is emailed, works once, and signs the account out everywhere.
- **Sign out.** "Sign out everywhere" ends the access tokens already issued, not only the refresh tokens.
- **Disable.** An operator can switch an account off and on. Off means its tokens stop at once.
- **Delete.** With its password an account deletes itself: no row and no stored file of it is left,
  and nothing of any other account changes.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models import db_models
from tests.test_two_account_isolation import changed, snapshot
from tests.two_account_world import build_world, stock

PASSWORD = "Tester-pass-123"
VERIFY, RESET = "/auth/verify-email?token=", "/auth/reset-password?token="


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        yield build_world(tmp_path_factory.mktemp("accounts"), patch)
    finally:
        patch.undo()


# --- what a person and the owner do ---------------------------------------------------------------

def post(world, path, who=None, **body):
    return world.call(who, "POST", path, json=body)


def invite(world, **options):
    """The owner issues a code. Returns the answer, which shows the code this one time."""
    response = post(world, "/admin/invites", world.owner, **{"label": "a friend", **options})
    assert response.status_code == 201, response.text[:300]
    return response.json()


def emailed_token(world, to, link):
    for mail in reversed(world.outbox):
        if mail.to == to and link in mail.html:
            return re.search(re.escape(link) + r"([A-Za-z0-9_\-]+)", mail.html).group(1)
    raise AssertionError(f"no email to {to} with {link}")


def mails(world, to, link):
    return [mail for mail in world.outbox if mail.to == to and link in mail.html]


def sign_up(world, email, code, password=PASSWORD, **more):
    """Sign up as a person would: with the code, and accepting the terms and privacy notice in force."""
    body = {"accepted_terms_version": world.legal["terms"], "accepted_privacy_version": world.legal["privacy"], **more}
    return post(world, "/api/auth/register", email=email, password=password, invite_code=code, **body)


def sign_in(world, email, password=PASSWORD):
    return post(world, "/api/auth/login", email=email, password=password, client_type="android")


def join(world, name=None, **choices):
    """A new person joins the way a tester will: code, sign-up, email link, sign-in."""
    name = name or f"tester{uuid4().hex[:8]}"
    email = f"{name}@example.com"
    assert sign_up(world, email, invite(world)["code"], **choices).status_code == 201
    assert post(world, "/api/auth/verify-email", token=emailed_token(world, email, VERIFY)).status_code == 200
    tokens = sign_in(world, email).json()
    with world.factory() as db:
        row = db.query(db_models.User).filter_by(email=email).one()
    return SimpleNamespace(name=name, email=email, sub=row.sub, db_id=row.id, token=tokens["access_token"],
                           refresh=tokens["refresh_token"], secrets=[row.sub, email, f"{name.upper()}-ONLY"])


def me(world, who):
    return world.call(who, "GET", "/api/auth/me").status_code


# --- join -----------------------------------------------------------------------------------------

def test_only_an_operator_can_issue_and_see_invite_codes(world):
    assert post(world, "/admin/invites", world.alice, label="mine").status_code == 404
    assert world.call(world.alice, "GET", "/admin/invites").status_code == 404
    assert post(world, "/admin/invites", None, label="mine").status_code == 401
    made = invite(world, label="for Carol")
    assert re.fullmatch(r"GC(-[A-Z2-9]{4}){3}", made["code"])
    listed = world.ok(world.owner, "GET", "/admin/invites").json()["invites"]
    mine = next(item for item in listed if item["id"] == made["id"])
    assert (mine["label"], mine["state"], mine["used_by_email"]) == ("for Carol", "unused", None)
    assert made["code"] not in world.call(world.owner, "GET", "/admin/invites").text      # shown once
    with world.factory() as db:                                                           # stored as a hash
        row = db.get(db_models.InviteCode, made["id"])
        assert made["code"] not in (row.code_hash or "") and len(row.code_hash) == 64


def test_sign_up_needs_a_code_that_is_valid_and_works_once(world):
    email = f"carol{uuid4().hex[:6]}@example.com"
    code = invite(world)["code"]
    for wrong in (None, "", "GC-AAAA-AAAA-AAAA", code[:-1] + ("A" if code[-1] != "A" else "B")):
        refused = sign_up(world, email, wrong)
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "invite_invalid", (wrong, refused.text)
    made = sign_up(world, email, code.lower().replace("-", " "))      # typed loosely; still the same code
    assert made.status_code == 201, made.text
    assert made.json()["verification_required"] is True and made.json().get("access_token") is None
    again = sign_up(world, f"second{uuid4().hex[:6]}@example.com", code)
    assert again.status_code == 400 and again.json()["detail"]["code"] == "invite_invalid"
    listed = world.ok(world.owner, "GET", "/admin/invites").json()["invites"]
    assert any(item["state"] == "used" and item["used_by_email"] == email for item in listed)


def test_sign_up_is_refused_while_a_real_mail_service_has_no_sender_address(world, monkeypatch):
    """Alpha M2.12: with no sender set the confirm email cannot go out, so the person would be left with a
    spent code and an account they cannot confirm. Writing emails to the log needs no sender."""
    code = invite(world)["code"]
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.delenv("EMAIL_FROM_ADDRESS", raising=False)
    refused = sign_up(world, f"nosender{uuid4().hex[:6]}@example.com", code)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "signup_not_configured"
    monkeypatch.setenv("EMAIL_FROM_ADDRESS", "hello@gradecast.example")
    assert sign_up(world, f"nosender{uuid4().hex[:6]}@example.com", code).status_code == 201      # the code was not spent


def test_sign_up_is_refused_until_the_web_address_for_its_links_is_set(world, monkeypatch):
    code = invite(world)["code"]
    monkeypatch.delenv("APP_BASE_URL")
    refused = sign_up(world, f"early{uuid4().hex[:6]}@example.com", code)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "signup_not_configured"
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    assert sign_up(world, f"early{uuid4().hex[:6]}@example.com", code).status_code == 201      # the code was not spent
    monkeypatch.setenv("AUTH_REGISTRATION_ENABLED", "false")                                  # the deployment's default
    assert sign_up(world, f"early{uuid4().hex[:6]}@example.com", invite(world)["code"]).status_code == 404


def test_a_failed_sign_up_does_not_spend_the_code(world):
    code = invite(world)["code"]
    assert sign_up(world, world.alice.email, code).status_code == 400            # the email is taken
    assert sign_up(world, f"short{uuid4().hex[:6]}@example.com", code, password="short").status_code == 422
    assert sign_up(world, f"fine{uuid4().hex[:6]}@example.com", code).status_code == 201


def test_an_expired_or_revoked_code_does_not_work(world):
    expired, revoked = invite(world, expires_in_days=1), invite(world)
    with world.factory() as db:
        db.get(db_models.InviteCode, expired["id"]).expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert world.call(world.owner, "POST", f"/admin/invites/{revoked['id']}/revoke").status_code == 200
    for made in (expired, revoked):
        refused = sign_up(world, f"late{uuid4().hex[:6]}@example.com", made["code"])
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "invite_invalid"
    states = {item["id"]: item["state"] for item in world.ok(world.owner, "GET", "/admin/invites").json()["invites"]}
    assert (states[expired["id"]], states[revoked["id"]]) == ("expired", "revoked")


def test_a_new_account_signs_in_only_after_following_its_email_link(world):
    email = f"dave{uuid4().hex[:6]}@example.com"
    assert sign_up(world, email, invite(world)["code"]).status_code == 201
    assert sign_in(world, email).status_code == 401
    token = emailed_token(world, email, VERIFY)
    assert "https://app.example.test/auth/verify-email?token=" in mails(world, email, VERIFY)[-1].html
    assert post(world, "/api/auth/verify-email", token="not-the-token").status_code == 400
    assert post(world, "/api/auth/verify-email", token=token).status_code == 200
    assert post(world, "/api/auth/verify-email", token=token).status_code == 400    # a link works once
    signed_in = sign_in(world, email)
    assert signed_in.status_code == 200 and signed_in.json()["user"]["email_verified"] is True
    account = SimpleNamespace(token=signed_in.json()["access_token"])
    entitlement = world.ok(account, "GET", "/account-settings/entitlement").json()
    assert (entitlement["tier"], entitlement["operator"], entitlement["hosted_books"]["used"]) == ("free", False, 0)


def test_the_email_link_can_be_sent_again_without_saying_who_has_an_account(world):
    email = f"erin{uuid4().hex[:6]}@example.com"
    assert sign_up(world, email, invite(world)["code"]).status_code == 201
    before = len(mails(world, email, VERIFY))
    known = post(world, "/api/auth/resend-verification", email=email)
    unknown = post(world, "/api/auth/resend-verification", email=f"nobody{uuid4().hex[:6]}@example.com")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (200, known.json())
    assert len(mails(world, email, VERIFY)) == before + 1
    assert post(world, "/api/auth/verify-email", token=emailed_token(world, email, VERIFY)).status_code == 200


# --- recover --------------------------------------------------------------------------------------

def test_a_password_is_reset_from_an_emailed_link_that_works_once(world):
    who = join(world)
    outbox = len(world.outbox)
    known = post(world, "/api/auth/password-reset/request", email=who.email)
    unknown = post(world, "/api/auth/password-reset/request", email=f"nobody{uuid4().hex[:6]}@example.com")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (200, known.json())
    assert len(world.outbox) == outbox + 1                               # one email, to the real account only
    token = emailed_token(world, who.email, RESET)
    assert "https://app.example.test/auth/reset-password?token=" in mails(world, who.email, RESET)[-1].html
    assert post(world, "/api/auth/password-reset/confirm", token=token, password="short").status_code == 422
    assert post(world, "/api/auth/password-reset/confirm", token="not-the-token", password="New-pass-456").status_code == 400
    assert post(world, "/api/auth/password-reset/confirm", token=token, password="New-pass-456").status_code == 200
    assert post(world, "/api/auth/password-reset/confirm", token=token, password="Other-pass-789").status_code == 400
    assert sign_in(world, who.email, PASSWORD).status_code == 401        # the old password is gone
    assert sign_in(world, who.email, "New-pass-456").status_code == 200
    assert me(world, who) == 401                                         # and so is every old session
    assert post(world, "/api/auth/refresh", refresh_token=who.refresh, client_type="android").status_code == 401


def test_a_reset_link_expires(world):
    who = join(world)
    assert post(world, "/api/auth/password-reset/request", email=who.email).status_code == 200
    token = emailed_token(world, who.email, RESET)
    with world.factory() as db:
        for row in db.query(db_models.VerificationToken).filter_by(user_id=who.db_id, token_type="password_reset"):
            row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert post(world, "/api/auth/password-reset/confirm", token=token, password="New-pass-456").status_code == 400
    assert sign_in(world, who.email, PASSWORD).status_code == 200


# --- sign out -------------------------------------------------------------------------------------

def test_signing_out_everywhere_ends_the_tokens_already_issued(world):
    who = join(world)
    assert me(world, who) == 200
    assert world.call(who, "POST", "/api/auth/logout-all").status_code == 200
    assert me(world, who) == 401
    assert post(world, "/api/auth/refresh", refresh_token=who.refresh, client_type="android").status_code == 401
    assert sign_in(world, who.email).status_code == 200                  # signing in again still works


# --- disable --------------------------------------------------------------------------------------

def test_an_operator_can_switch_an_account_off_and_on(world):
    who = join(world)
    item = world.item(who, "Kept while disabled")
    assert world.call(world.alice, "POST", f"/admin/accounts/{who.sub}/disable").status_code == 404
    accounts = world.ok(world.owner, "GET", "/admin/accounts").json()["accounts"]
    assert next(a for a in accounts if a["sub"] == who.sub)["enabled"] is True
    assert world.call(world.owner, "POST", f"/admin/accounts/{who.sub}/disable").status_code == 200
    assert me(world, who) == 401                                         # its tokens stop at once
    assert sign_in(world, who.email).status_code == 401
    assert post(world, "/api/auth/refresh", refresh_token=who.refresh, client_type="android").status_code == 401
    with world.factory() as db:                                          # its records are kept
        assert db.get(db_models.Collection, item) is not None
    assert world.call(world.owner, "POST", f"/admin/accounts/{who.sub}/enable").status_code == 200
    assert me(world, who) == 401                                         # the old token does not come back
    again = sign_in(world, who.email)
    assert again.status_code == 200
    assert world.call(SimpleNamespace(token=again.json()["access_token"]), "GET", f"/api/collection/{item}").status_code == 200
    assert world.call(world.owner, "POST", f"/admin/accounts/{uuid4()}/disable").status_code == 404
    assert world.call(world.owner, "POST", f"/admin/accounts/{world.owner.sub}/disable").status_code == 409


# --- the same tools on the command line -----------------------------------------------------------

def test_the_operator_command_line_issues_codes_and_switches_accounts(world, capsys):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("accounts_cli", Path(__file__).resolve().parents[1] / "scripts" / "accounts.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    run = lambda *argv: (cli.main(list(argv)), capsys.readouterr().out)[1]

    code = re.search(r"GC(-[A-Z2-9]{4}){3}", run("invite", "--label", "by hand")).group(0)
    email = f"frank{uuid4().hex[:6]}@example.com"
    assert sign_up(world, email, code).status_code == 201
    assert "by hand" in run("invites") and email in run("invites")
    link = run("link", "verify", email).strip()                       # for when email delivery is not set up
    assert link.startswith("https://app.example.test/auth/verify-email?token=")
    assert post(world, "/api/auth/verify-email", token=link.split("token=")[1]).status_code == 200
    assert sign_in(world, email).status_code == 200
    assert email in run("list")
    assert "off" in run("disable", email) and sign_in(world, email).status_code == 401
    assert "on" in run("enable", email) and sign_in(world, email).status_code == 200
    reset = run("link", "reset", email).strip().split("token=")[1]
    assert post(world, "/api/auth/password-reset/confirm", token=reset, password="By-hand-pass-1").status_code == 200
    with pytest.raises(SystemExit):
        cli.main(["disable", world.owner.email])                      # not the operator's own account


def test_the_photo_stores_delete_one_object_and_say_whether_it_was_there(tmp_path):
    from app.services.capture_object_store import LocalCaptureObjectStore, S3CaptureObjectStore

    local = LocalCaptureObjectStore(tmp_path / "archive")
    handle, staged = local.staging_file()
    with handle:
        handle.write(b"photo")
    local.put_immutable(staged, "users/k/photo.jpg", __import__("hashlib").sha256(b"photo").hexdigest(), 5, "image/jpeg")
    assert local.delete("users/k/photo.jpg") is True and local.head("users/k/photo.jpg") is None
    assert local.delete("users/k/photo.jpg") is False
    with pytest.raises(ValueError):
        local.delete("../outside")

    class Bucket:                           # just enough of an S3 client
        def __init__(self):
            self.objects, self.deleted = {"capture-archive/users/k/photo.jpg": b"photo"}, []

        def head_object(self, Bucket, Key):
            if Key not in self.objects:
                raise KeyError(Key)
            return {"ContentLength": len(self.objects[Key]), "Metadata": {}}

        def delete_object(self, Bucket, Key):
            self.deleted.append(Key)
            self.objects.pop(Key, None)

    remote = object.__new__(S3CaptureObjectStore)
    remote.bucket, remote.prefix, remote.client = "bucket", "capture-archive", Bucket()
    assert remote.delete("users/k/photo.jpg") is True and remote.delete("users/k/photo.jpg") is False
    assert remote.client.deleted == ["capture-archive/users/k/photo.jpg"]


def test_migration_030_goes_up_and_down(tmp_path):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    spec = importlib.util.spec_from_file_location(
        "m030", Path(__file__).resolve().parents[1] / "migrations" / "versions" / "030_accounts.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    # Its own database, so it cannot disturb the tables the other tests here are using.
    engine = create_engine(os.getenv("MIGRATION_030_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'm030.db'}")
    names = lambda: set(inspect(engine).get_table_names())

    def apply(step):
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()

    apply(migration.upgrade)
    assert {"invite_codes", "account_deletions"} <= names()
    assert {column["name"] for column in inspect(engine).get_columns("invite_codes")} == {
        column.name for column in db_models.InviteCode.__table__.columns}
    assert {column["name"] for column in inspect(engine).get_columns("account_deletions")} == {
        column.name for column in db_models.AccountDeletion.__table__.columns}
    apply(migration.downgrade)
    assert not {"invite_codes", "account_deletions"} & names()
    engine.dispose()


def test_migration_032_goes_up_and_down(tmp_path):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    spec = importlib.util.spec_from_file_location(
        "m032", Path(__file__).resolve().parents[1] / "migrations" / "versions" / "032_allowance_memory.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(os.getenv("MIGRATION_032_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'm032.db'}")

    def apply(step):
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()

    apply(migration.upgrade)
    assert {column["name"] for column in inspect(engine).get_columns("allowance_memory")} == {
        column.name for column in db_models.AllowanceMemory.__table__.columns}
    apply(migration.downgrade)
    assert "allowance_memory" not in inspect(engine).get_table_names()
    engine.dispose()


# --- delete ---------------------------------------------------------------------------------------

def rows_of(world, who):
    """{table: count} of every row that carries the account's id, and its stored files."""
    from app.services.capture_intake import _opaque_user_key

    theirs, found = {who.sub, who.db_id}, {}
    with world.engine.connect() as connection:
        for table in db_models.Base.metadata.sorted_tables:
            names = [column.name for column in table.columns]
            count = sum(1 for values in connection.execute(table.select())
                        if dict(zip(names, values)).get("user_id") in theirs
                        or (table.name == "users" and dict(zip(names, values)).get("id") == who.db_id))
            if count:
                found[table.name] = count
    prefix = world.store.objects_dir / "users" / _opaque_user_key(who.sub)
    files = [path for path in prefix.rglob("*") if path.is_file()] if prefix.exists() else []
    return found, files


def test_deleting_an_account_removes_everything_of_it_and_nothing_else(world):
    who = join(world)
    stock(world, who)                                    # books, photos, jobs, a review, a collection, a key
    had_rows, had_files = rows_of(world, who)
    assert len(had_rows) >= 12 and len(had_files) >= 15, (had_rows, len(had_files))
    others = snapshot(world, who)

    assert post(world, "/api/auth/delete-account", who, password="not-my-password").status_code == 401
    assert post(world, "/api/auth/delete-account", None, password=PASSWORD).status_code == 401
    assert post(world, "/api/auth/delete-account", world.alice, password=PASSWORD).status_code == 401   # another account's password
    assert rows_of(world, who) == (had_rows, had_files)

    gone = post(world, "/api/auth/delete-account", who, password=PASSWORD)
    assert gone.status_code == 200, gone.text[:300]
    assert rows_of(world, who) == ({}, [])
    # Outside the account exactly three things changed: the record of the deletion was added, the
    # invite code the account had used no longer points at it (the code stays spent), and the number
    # of included books it used is remembered under a one-way code of its email.
    assert sorted(changed(others, snapshot(world, who))) == ["account_deletions: 1 row(s) differ",
                                                             "allowance_memory: 1 row(s) differ",
                                                             "invite_codes: 2 row(s) differ"]
    with world.factory() as db:
        assert db.query(db_models.InviteCode).filter_by(used_by=who.sub).count() == 0
    assert me(world, who) == 401
    assert sign_in(world, who.email).status_code == 401
    assert post(world, "/api/auth/refresh", refresh_token=who.refresh, client_type="android").status_code == 401
    with world.factory() as db:                          # the record of the deletion names no one
        record = db.query(db_models.AccountDeletion).order_by(db_models.AccountDeletion.deleted_at.desc()).first()
        assert record.objects_deleted == len(had_files) and record.reason == "self"
        assert who.sub not in repr(vars(record)) and who.email not in repr(vars(record))
    assert sign_up(world, who.email, invite(world)["code"]).status_code == 201     # the email is free again


def test_deleting_and_joining_again_does_not_renew_the_included_books(world):
    """Robert, 10 Nov 2026: remember usage. What is kept is a keyed one-way code of the email with a
    number, not the email, and it is used up when the same address joins again."""
    name = f"returning{uuid4().hex[:6]}"
    email = f"{name}@example.com"
    first = join(world, name)
    for index in range(3):
        world.book(first, f"{name}-book-{index}", "graded")           # three included books used
    used = lambda who: world.ok(who, "GET", "/account-settings/entitlement").json()["hosted_books"]["used"]
    assert used(first) == 3
    assert post(world, "/api/auth/delete-account", first, password=PASSWORD).status_code == 200
    with world.factory() as db:
        kept = db.query(db_models.AllowanceMemory).all()
        mine = [row for row in kept if row.books_used == 3]
        assert len(mine) == 1 and len(mine[0].email_hash) == 64
        assert email not in repr([vars(row) for row in kept]) and first.sub not in repr([vars(row) for row in kept])
        key = mine[0].email_hash

    # The same address in different capitals is the same person; another address starts fresh.
    assert sign_up(world, email.upper().replace("@EXAMPLE.COM", "@example.com"), invite(world)["code"]).status_code == 201
    with world.factory() as db:
        row = db.query(db_models.User).filter(db_models.User.email.ilike(email)).one()
        again_email = row.email
    assert post(world, "/api/auth/verify-email", token=emailed_token(world, again_email, VERIFY)).status_code == 200
    again = SimpleNamespace(token=sign_in(world, again_email).json()["access_token"], name=name, sub=row.sub, secrets=[])
    assert used(again) == 3                                           # carried over, not renewed
    with world.factory() as db:
        assert db.get(db_models.AllowanceMemory, key) is None         # used up: the account carries it now
        carried = db.query(db_models.HostedBookLedger).filter_by(user_id=row.sub, kind="consume").one()
        assert (carried.books, carried.reason, carried.job_id, carried.submission_id) == (3, "carried_over", None, None)
    assert used(join(world)) == 0

    world.book(again, f"{name}-book-again", "graded")                 # a fourth book, then delete again
    assert used(again) == 4
    assert post(world, "/api/auth/delete-account", again, password=PASSWORD).status_code == 200
    with world.factory() as db:
        assert db.get(db_models.AllowanceMemory, key).books_used == 4


def test_an_account_that_used_no_books_leaves_nothing_behind(world):
    who = join(world)
    with world.factory() as db:
        before = db.query(db_models.AllowanceMemory).count()
    assert post(world, "/api/auth/delete-account", who, password=PASSWORD).status_code == 200
    with world.factory() as db:
        assert db.query(db_models.AllowanceMemory).count() == before


def test_an_account_with_a_book_being_graded_is_asked_to_wait(world):
    who = join(world)
    book = world.book(who, "being-graded", "ready")
    world.submit(who, book.id)
    refused = post(world, "/api/auth/delete-account", who, password=PASSWORD)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "grading_in_progress"
    assert me(world, who) == 200


def test_an_operator_account_is_not_deleted_this_way(world):
    refused = post(world, "/api/auth/delete-account", world.owner, password="correct horse")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "operator_account"
    assert me(world, world.owner) == 200

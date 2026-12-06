"""Terms, the privacy notice and the optional training choice (alpha plan M1.6, decision D8).

"Sign-up stores the accepted version and the choice; label export skips accounts that did not opt in."

- The terms and the privacy notice are files with a version and a status, served to anyone. While
  either is still a draft, sign-up in strict mode is refused.
- Sign-up must name the versions in force. They are recorded with the training choice, which is off
  unless the person turns it on, in the same transaction that creates the account.
- An account reads and changes its own training choice. Every change is kept, not overwritten.
- One rule decides whose audits may leave as training labels: an operator's always; a registered
  account's only while its latest choice is "yes"; a registered account with no recorded choice never.
  Data under an id that is not a registered account (the owner's history from before accounts) is
  untouched. Both database label exports go through that rule.
"""
from uuid import uuid4

import pytest

from app.models import db_models
from tests.test_accounts import emailed_token, invite, join, post, sign_up, VERIFY
from tests.two_account_world import build_world, write_legal_documents


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    try:
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        yield build_world(tmp_path_factory.mktemp("consent"), patch)
    finally:
        patch.undo()


def consents(world, sub):
    with world.factory() as db:
        return [(row.kind, row.version, row.granted, row.source) for row in
                db.query(db_models.AccountConsent).filter_by(user_id=sub).order_by(db_models.AccountConsent.recorded_at,
                                                                                   db_models.AccountConsent.kind)]


def choice(world, who):
    return world.ok(who, "GET", "/account-settings/training-choice").json()


# --- the documents --------------------------------------------------------------------------------

def test_anyone_can_read_the_terms_and_the_privacy_notice_with_their_versions(world):
    listed = world.call(None, "GET", "/api/auth/legal")
    assert listed.status_code == 200
    assert listed.json() == {"ready": True, "documents": [
        {"name": "terms", "title": "Terms of Use", "version": "test-terms-1", "status": "final"},
        {"name": "privacy", "title": "Privacy Notice", "version": "test-privacy-1", "status": "final"}]}
    terms = world.call(None, "GET", "/api/auth/legal/terms").json()
    assert (terms["version"], terms["status"]) == ("test-terms-1", "final") and "The terms text for tests." in terms["text"]
    assert world.call(None, "GET", "/api/auth/legal/secrets").status_code == 404
    assert world.call(None, "GET", "/api/auth/legal/..%2Fterms").status_code == 404


def test_the_documents_this_repository_ships_are_drafts_until_the_owner_finishes_them():
    from app.services import consent

    shipped = consent.documents(consent.DEFAULT_DOCUMENTS_DIR)
    assert set(shipped) == {"terms", "privacy"}
    for document in shipped.values():
        assert document["version"] and len(document["text"]) > 800
    assert consent.ready(consent.DEFAULT_DOCUMENTS_DIR) is False      # a draft, or a blank the owner must fill


def test_sign_up_is_refused_while_a_document_is_still_a_draft(world, tmp_path, monkeypatch):
    code = invite(world)["code"]
    monkeypatch.setenv("LEGAL_DOCUMENTS_DIR", str(write_legal_documents(tmp_path / "drafts", status="draft")))
    assert world.call(None, "GET", "/api/auth/legal").json()["ready"] is False
    refused = sign_up(world, f"early{uuid4().hex[:6]}@example.com", code)
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "signup_not_configured"
    monkeypatch.setenv("LEGAL_DOCUMENTS_DIR", str(write_legal_documents(
        tmp_path / "blanks", versions={"terms": "t-2", "privacy": "p-2"})))
    (tmp_path / "blanks" / "privacy.md").write_text(
        "Title: Privacy Notice\nVersion: p-2\nStatus: final\n\nWrite to [[OWNER TO FILL: contact address]].\n")
    assert world.call(None, "GET", "/api/auth/legal").json()["ready"] is False      # a blank left unfilled


# --- sign-up --------------------------------------------------------------------------------------

def test_sign_up_must_accept_the_versions_in_force(world):
    email, code = f"gina{uuid4().hex[:6]}@example.com", invite(world)["code"]
    for body in ({"accepted_terms_version": None, "accepted_privacy_version": None},
                 {"accepted_terms_version": "an-older-version"},
                 {"accepted_privacy_version": "an-older-version"}):
        refused = sign_up(world, email, code, **body)
        assert refused.status_code == 400 and refused.json()["detail"]["code"] == "terms_not_accepted", refused.text
        assert refused.json()["detail"]["current"] == {"terms": "test-terms-1", "privacy": "test-privacy-1"}
    assert sign_up(world, email, code).status_code == 201             # the refusals did not spend the code


def test_sign_up_records_what_was_accepted_and_the_training_choice(world):
    quiet, keen = join(world), join(world, training_opt_in=True)
    assert consents(world, quiet.sub) == [("privacy", "test-privacy-1", True, "signup"),
                                         ("terms", "test-terms-1", True, "signup"),
                                         ("training", "test-privacy-1", False, "signup")]      # off unless asked for
    assert consents(world, keen.sub)[-1] == ("training", "test-privacy-1", True, "signup")
    assert choice(world, quiet)["opted_in"] is False and choice(world, keen)["opted_in"] is True


def test_nothing_is_recorded_when_the_sign_up_fails(world):
    email = f"hank{uuid4().hex[:6]}@example.com"
    assert sign_up(world, email, "GC-AAAA-AAAA-AAAA", training_opt_in=True).status_code == 400
    assert sign_up(world, world.alice.email, invite(world)["code"], training_opt_in=True).status_code == 400
    with world.factory() as db:
        assert db.query(db_models.User).filter_by(email=email).count() == 0
        assert db.query(db_models.AccountConsent).filter_by(user_id=world.alice.sub, source="signup").count() == 0


# --- the choice -----------------------------------------------------------------------------------

def test_an_account_changes_its_own_training_choice_and_every_change_is_kept(world):
    who, other = join(world), join(world)
    assert choice(world, who)["opted_in"] is False
    assert world.call(who, "PUT", "/account-settings/training-choice", json={"opted_in": True}).json()["opted_in"] is True
    assert world.call(who, "PUT", "/account-settings/training-choice", json={"opted_in": False}).json()["opted_in"] is False
    assert world.call(who, "PUT", "/account-settings/training-choice", json={"opted_in": True}).status_code == 200
    assert [row[2:] for row in consents(world, who.sub) if row[0] == "training"] == [
        (False, "signup"), (True, "settings"), (False, "settings"), (True, "settings")]
    assert choice(world, who)["opted_in"] is True and choice(world, other)["opted_in"] is False
    assert world.call(None, "GET", "/account-settings/training-choice").status_code == 401
    assert world.call(who, "PUT", "/account-settings/training-choice", json={"opted_in": "maybe"}).status_code == 422


def test_an_account_from_before_the_choice_existed_has_not_opted_in(world):
    assert choice(world, world.alice) == {"opted_in": False, "recorded_at": None, "operator": False}
    assert choice(world, world.owner)["operator"] is True              # the owner's own data is the owner's


# --- the rule and the exports ---------------------------------------------------------------------

def test_the_rule_for_whose_audits_may_become_training_labels(world):
    from app.services import consent

    keen, quiet = join(world, training_opt_in=True), join(world)
    turned_off = join(world, training_opt_in=True)
    assert world.call(turned_off, "PUT", "/account-settings/training-choice", json={"opted_in": False}).status_code == 200
    with world.factory() as db:
        excluded = consent.excluded_from_training(db)
        for who, expected in ((keen, False), (quiet, True), (turned_off, True), (world.alice, True), (world.owner, False)):
            assert (who.sub in excluded) is expected, who.name
            assert consent.may_train_on(db, who.sub) is (not expected), who.name
        assert "dev_user_123" not in excluded and consent.may_train_on(db, "dev_user_123")      # not a registered account


def test_the_label_export_skips_accounts_that_did_not_opt_in(world):
    from scripts.export_audit_training_candidates import build_export

    keen, quiet = join(world, training_opt_in=True), join(world)
    with world.factory() as db:
        for user_id in (keen.sub, quiet.sub, world.owner.sub, "dev_user_123"):
            for view in ("front_flat", "back_flat"):
                db.add(db_models.AuditSession(audit_session_id=f"capture:{user_id}-book:{view}", user_id=user_id, view=view))
        db.commit()
    with world.factory() as db:
        exported = build_export(db, exported_at="2026-11-10T00:00:00+00:00")
        assert exported["case_count"] == 6                              # three accounts' books, two views each
        assert exported["training_consent"] == {"accounts_skipped": 1, "cases_skipped": 2}
        assert quiet.sub not in repr(exported)
        only_quiet = build_export(db, exported_at="2026-11-10T00:00:00+00:00", user_id=quiet.sub)
        assert (only_quiet["case_count"], only_quiet["training_consent"]["cases_skipped"]) == (0, 2)
    assert world.call(quiet, "PUT", "/account-settings/training-choice", json={"opted_in": True}).status_code == 200
    with world.factory() as db:                                         # the choice is read at export time
        assert build_export(db, exported_at="2026-11-10T00:00:00+00:00")["case_count"] == 8


def test_an_export_cannot_run_blind_to_who_the_owner_is(world, monkeypatch):
    """Without the operator ids the owner would look like an account that never opted in, and the
    owner's own audits would silently drop out of the export. It must stop instead."""
    from app.services import consent

    monkeypatch.delenv("OPERATOR_USER_IDS")
    with world.factory() as db:
        with pytest.raises(consent.OwnerUnknown):
            consent.excluded_from_training(db)
        assert world.owner.sub not in consent.excluded_from_training(db, owners={world.owner.sub})
        with pytest.raises(consent.TrainingUseRefused):
            consent.require_training_use(db, world.alice.sub, owners={world.owner.sub})
        consent.require_training_use(db, world.owner.sub, owners={world.owner.sub})


def test_the_privacy_notice_says_what_survives_a_deleted_account():
    from app.services import consent

    text = consent.documents(consent.DEFAULT_DOCUMENTS_DIR)["privacy"]["text"]
    assert "one-way code made from your email address" in text and "included books you used" in text


def test_migration_031_goes_up_and_down(tmp_path):
    import importlib.util
    import os
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    spec = importlib.util.spec_from_file_location(
        "m031", Path(__file__).resolve().parents[1] / "migrations" / "versions" / "031_account_consents.py")
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(os.getenv("MIGRATION_031_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'm031.db'}")

    def apply(step):
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                step()

    apply(migration.upgrade)
    assert {column["name"] for column in inspect(engine).get_columns("account_consents")} == {
        column.name for column in db_models.AccountConsent.__table__.columns}
    apply(migration.downgrade)
    assert "account_consents" not in inspect(engine).get_table_names()
    engine.dispose()

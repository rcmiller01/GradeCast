"""The first run of a self-hosted copy (alpha plan M3, item 3.6: "one compose file, one settings example,
first-user setup ... Done when: a stranger gets the API and web app running from the README alone").

- **Setup before the API.** `scripts/self_host_setup.py` is what the compose file's `setup` service runs
  before the API starts: it brings the database to the newest schema and makes the photo store's bucket
  when it is missing. Any failure ends it with a non-zero exit, so the API never starts on a half-made
  database. (The API's own start-up migration only prints a failure and carries on.)
- **The first account.** `scripts/accounts.py first-user EMAIL` makes the owner's account, confirmed, so
  the owner can sign in without an invite code, published terms or a mail service. It works only while
  there are no accounts at all; everyone after the owner joins with an invite. It prints the account's
  id for OPERATOR_USER_IDS, and never the password.
"""
import importlib.util
import io
from pathlib import Path

import bcrypt
import pytest
from botocore.exceptions import ClientError
from sqlalchemy.orm import sessionmaker

from app.core import database
from app.models import db_models
from tests.two_account_world import _engine

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PASSWORD = "Owner-pass-12345"


def script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- setup: migrations, then the bucket -----------------------------------------------------------

def refusal(status, operation):
    return ClientError({"Error": {"Code": str(status)}, "ResponseMetadata": {"HTTPStatusCode": status}}, operation)


class Store:
    def __init__(self, has=(), head_error=None):
        self.buckets, self.head_error, self.created = set(has), head_error, []

    def head_bucket(self, Bucket):
        if self.head_error:
            raise self.head_error
        if Bucket not in self.buckets:
            raise refusal(404, "HeadBucket")
        return {}

    def create_bucket(self, Bucket):
        self.buckets.add(Bucket)
        self.created.append(Bucket)


def test_setup_makes_the_bucket_when_it_is_missing_and_leaves_one_that_is_there():
    setup = script("self_host_setup")
    store = Store()
    assert setup.ensure_bucket(store, "gradecast-photos") == "created" and store.created == ["gradecast-photos"]
    assert setup.ensure_bucket(store, "gradecast-photos") == "present" and store.created == ["gradecast-photos"]


def test_a_store_that_refuses_for_another_reason_stops_setup():
    """403 means the keys are wrong, not that the bucket is missing: making one would hide that."""
    setup = script("self_host_setup")
    store = Store(head_error=refusal(403, "HeadBucket"))
    with pytest.raises(ClientError):
        setup.ensure_bucket(store, "gradecast-photos")
    assert store.created == []


SETTINGS = {"DATABASE_URL": "postgresql://gradecast:pw@postgres:5432/gradecast", "CAPTURE_S3_BUCKET": "gradecast-photos"}


def test_setup_migrates_first_then_makes_the_bucket(monkeypatch, capsys):
    setup = script("self_host_setup")
    for key, value in SETTINGS.items():
        monkeypatch.setenv(key, value)
    steps, store = [], Store()
    assert setup.main([], client=store, migrate=lambda url: steps.append(("migrate", url))) == 0
    assert steps == [("migrate", SETTINGS["DATABASE_URL"])] and store.created == ["gradecast-photos"]
    out = capsys.readouterr().out
    assert "database" in out and "gradecast-photos" in out and "pw@" not in out          # never the password


def test_a_failed_migration_ends_setup_with_an_error_and_no_bucket(monkeypatch, capsys):
    setup = script("self_host_setup")
    for key, value in SETTINGS.items():
        monkeypatch.setenv(key, value)
    store = Store()

    def broken(url):
        raise RuntimeError("relation already exists")
    assert setup.main([], client=store, migrate=broken) == 1
    assert store.created == [] and "relation already exists" in capsys.readouterr().err


def test_setup_waits_for_a_store_that_is_still_starting(monkeypatch):
    """Compose starts setup once the store's container runs, which can be before it answers."""
    from botocore.exceptions import EndpointConnectionError

    setup = script("self_host_setup")
    for key, value in SETTINGS.items():
        monkeypatch.setenv(key, value)
    store, waits = Store(), []
    real_head = store.head_bucket
    answers = iter([EndpointConnectionError(endpoint_url="http://store:9000"),
                    EndpointConnectionError(endpoint_url="http://store:9000")])

    def head_bucket(Bucket):
        for error in answers:
            raise error
        return real_head(Bucket=Bucket)
    store.head_bucket = head_bucket
    assert setup.main([], client=store, migrate=lambda url: None, wait=waits.append) == 0
    assert store.created == ["gradecast-photos"] and len(waits) == 2


def test_setup_gives_up_on_a_store_that_never_answers(monkeypatch, capsys):
    from botocore.exceptions import EndpointConnectionError

    setup = script("self_host_setup")
    for key, value in SETTINGS.items():
        monkeypatch.setenv(key, value)
    store = Store(head_error=EndpointConnectionError(endpoint_url="http://store:9000"))
    assert setup.main([], client=store, migrate=lambda url: None, wait=lambda seconds: None) == 1
    assert "store" in capsys.readouterr().err


def test_setup_without_its_settings_names_what_is_missing(monkeypatch, capsys):
    setup = script("self_host_setup")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CAPTURE_S3_BUCKET", raising=False)
    assert setup.main([], client=Store(), migrate=lambda url: None) == 2
    err = capsys.readouterr().err
    assert "DATABASE_URL" in err and "CAPTURE_S3_BUCKET" in err


# --- the first account ----------------------------------------------------------------------------

@pytest.fixture
def empty_database(monkeypatch):
    from app.services import local_auth_service

    for key in ("APP_ENV", "ENVIRONMENT", "ENV", "OPERATOR_USER_IDS", "DEALER_USER_IDS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_AUTH_STRICT", "true")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-with-at-least-32-bytes")
    monkeypatch.delenv("TWO_ACCOUNT_TEST_DATABASE_URL", raising=False)          # always the in-memory one here
    engine = _engine(monkeypatch)
    db_models.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", factory)
    monkeypatch.setattr(local_auth_service, "hash_password",
                        lambda password: bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode())
    return factory


def first_user(monkeypatch, *argv, stdin=PASSWORD + "\n"):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return script("accounts").main(["first-user", *argv, "--password-stdin"])


def test_the_first_user_is_made_confirmed_and_can_sign_in_in_strict_mode(empty_database, monkeypatch, capsys):
    from app.services import local_auth_service

    assert first_user(monkeypatch, "owner@example.com") == 0
    out = capsys.readouterr().out
    with empty_database() as db:
        user = db.query(db_models.User).one()
    assert user.email == "owner@example.com" and user.email_verified and user.account_status == "CONFIRMED"
    assert f"OPERATOR_USER_IDS={user.sub}" in out and PASSWORD not in out
    assert local_auth_service.authenticate_user("owner@example.com", PASSWORD).sub == user.sub


def test_there_is_only_one_first_user(empty_database, monkeypatch, capsys):
    assert first_user(monkeypatch, "owner@example.com") == 0
    with pytest.raises(SystemExit) as refused:
        first_user(monkeypatch, "second@example.com")
    assert "invite" in str(refused.value)                       # everyone after the owner joins with a code
    with empty_database() as db:
        assert [u.email for u in db.query(db_models.User).all()] == ["owner@example.com"]


def test_the_first_user_needs_an_email_address_that_sign_in_accepts(empty_database, monkeypatch):
    """Sign-in refuses reserved names such as example.test (found 12 Nov following the README): an
    account made with one could never sign in."""
    with pytest.raises(SystemExit) as refused:
        first_user(monkeypatch, "owner@example.test")
    assert "email" in str(refused.value).lower()
    with empty_database() as db:
        assert db.query(db_models.User).count() == 0


@pytest.mark.parametrize("stdin", ["short\n", "\n"])
def test_the_first_user_needs_a_password_of_eight_or_more(empty_database, monkeypatch, stdin):
    with pytest.raises(SystemExit) as refused:
        first_user(monkeypatch, "owner@example.com", stdin=stdin)
    assert "8" in str(refused.value)
    with empty_database() as db:
        assert db.query(db_models.User).count() == 0

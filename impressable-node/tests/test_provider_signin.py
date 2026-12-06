"""Sign in with Google and Apple: the server side (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls").

The real app in strict mode on SQLite. Identity tokens are signed here with test RSA keys and the
providers' published keys are a stand-in (no network): ``provider_signin._fetch_jwks`` is replaced.

- **The token.** Checked against the provider's keys, issuer, audience, expiry (60 s leeway) and,
  when it carries one, the nonce (Apple: sha256 hex of the raw nonce; Google: the raw nonce). Any
  failure is 401 with one wording. Keys are cached for an hour and fetched again once on an unknown kid.
- **The account.** A linked identity signs in; else an account with the same verified email is linked
  once; else a new account, only while sign-up is open and with an invite code and the current
  terms (409 ``signup_required`` without them, 403 when sign-up is closed).
- **The hand-off.** A one-time code (stored hashed, five minutes) for a verified token and a PKCE-style
  challenge; redeemed with the verifier. 409 does not use the code up; a sign-in does.
- **Deleting an account** removes its identities.
"""
import base64
import hashlib
import importlib.util
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import bcrypt
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from app.models import db_models
from tests.two_account_world import CLEARED_ENV, LEGAL_VERSIONS, STRICT_ENV, World, _account, _engine, write_legal_documents

GOOGLE_AUD = "google-web-client.apps.example.test"
APPLE_SERVICES = "com.comicgrader.web.test"
APPLE_BUNDLES = "com.comicgrader.gradecast, com.comicgrader.other"
FAILED = {"detail": "That sign-in could not be checked. Try again."}
CLOSED = {"detail": "New accounts are not open yet."}
ISSUERS = {"google": "https://accounts.google.com", "apple": "https://appleid.apple.com"}


def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEYS = {"g-1": rsa_key(), "a-1": rsa_key(), "rotated": rsa_key(), "stranger": rsa_key()}


def jwk(kid):
    data = RSAAlgorithm.to_jwk(KEYS[kid].public_key(), as_dict=True)
    return {**data, "kid": kid, "alg": "RS256", "use": "sig"}


class Published:
    """What the providers publish. ``keys`` per provider can change mid-test (a key rotation)."""

    def __init__(self):
        self.keys = {"google": ["g-1"], "apple": ["a-1"]}
        self.fetches = {"google": 0, "apple": 0}

    def fetch(self, provider):
        self.fetches[provider] += 1
        return {"keys": [jwk(kid) for kid in self.keys[provider]]}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    from app.core import database
    from app.core.limiter import limiter
    from app.main import app
    from app.services import capture_object_store, email_service, local_auth_service
    from app.services.capture_object_store import LocalCaptureObjectStore
    from sqlalchemy.orm import sessionmaker

    tmp_path = tmp_path_factory.mktemp("provider_signin")
    patch = pytest.MonkeyPatch()
    try:
        for key in CLEARED_ENV + ("AUTH_REGISTRATION_ENABLED",):
            patch.delenv(key, raising=False)
        for key, value in STRICT_ENV.items():
            patch.setenv(key, value)
        patch.setenv("APP_BASE_URL", "https://app.example.test")
        patch.setenv("LEGAL_DOCUMENTS_DIR", str(write_legal_documents(tmp_path / "legal")))
        patch.setenv("GOOGLE_OAUTH_WEB_CLIENT_ID", GOOGLE_AUD)
        patch.setenv("APPLE_SIGNIN_SERVICES_ID", APPLE_SERVICES)
        patch.setenv("APPLE_SIGNIN_BUNDLE_IDS", APPLE_BUNDLES)
        engine = _engine(patch)
        db_models.Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        patch.setattr(database, "_engine", engine)
        patch.setattr(database, "_SessionLocal", factory)
        store = LocalCaptureObjectStore(tmp_path / "archive")
        patch.setattr(capture_object_store, "_capture_store", store)
        patch.setattr(limiter, "enabled", False)
        patch.setattr(local_auth_service, "hash_password",
                      lambda password: bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode())
        made = World(TestClient(app, raise_server_exceptions=False), factory, store, engine)

        async def keep(to_email, subject, html_body, text_body=None):
            made.outbox.append(SimpleNamespace(to=to_email, subject=subject, html=html_body, text=text_body))
            return True

        patch.setattr(email_service, "send_email", keep)
        made.owner = _account(made, "owner")
        patch.setenv("OPERATOR_USER_IDS", made.owner.sub)
        yield made
    finally:
        patch.undo()


@pytest.fixture
def published(monkeypatch):
    from app.services import provider_signin

    keys = Published()
    monkeypatch.setattr(provider_signin, "_fetch_jwks", keys.fetch)
    provider_signin._JWKS_CACHE.clear()
    yield keys
    provider_signin._JWKS_CACHE.clear()


# --- tokens as the providers make them ------------------------------------------------------------

def token(provider="google", sub=None, email=None, verified=True, aud=None, iss=None, exp_in=600, kid=None,
          signer=None, nonce=None, hd="example.com", **claims):
    now = int(time.time())
    body = {"iss": iss or ISSUERS[provider], "aud": aud or (GOOGLE_AUD if provider == "google" else APPLE_SERVICES),
            "sub": sub or f"{provider}-{uuid4().hex[:10]}", "iat": now - 5, "exp": now + exp_in, **claims}
    if email is not None:
        body["email"] = email
        body["email_verified"] = verified
    # Positive Google linking fixtures are hosted Workspace accounts.
    if provider == "google" and hd is not None:
        body["hd"] = hd
    if nonce is not None:
        body["nonce"] = nonce
    kid = kid or ("g-1" if provider == "google" else "a-1")
    return jwt.encode(body, KEYS[signer or kid], algorithm="RS256", headers={"kid": kid})


def sha_hex(text):
    return hashlib.sha256(text.encode()).hexdigest()


def challenge_of(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def signup_fields(world, code):
    return {"invite_code": code, "accepted_terms_version": world.legal["terms"],
            "accepted_privacy_version": world.legal["privacy"]}


def sign_in(world, provider, id_token, nonce=None, client_type="android", **more):
    return world.client.post(f"/api/auth/provider/{provider}", json={
        "id_token": id_token, "nonce": nonce, "device_id": "phone-1", "client_type": client_type, **more})


def invite(world):
    response = world.call(world.owner, "POST", "/admin/invites", json={"label": "provider test"})
    assert response.status_code == 201, response.text[:300]
    return response.json()


def person(world, name=None):
    """An ordinary email-and-password account, confirmed."""
    return _account(world, name or f"p{uuid4().hex[:8]}")


def identities(world, user_id=None, provider=None, subject=None):
    with world.factory() as db:
        query = db.query(db_models.OAuthIdentity)
        if user_id is not None:
            query = query.filter_by(user_id=user_id)
        if provider is not None:
            query = query.filter_by(provider=provider, subject=subject)
        return query.all()


# --- what the apps are told -----------------------------------------------------------------------

def test_status_lists_the_providers_and_their_client_ids(world):
    providers = world.client.get("/api/auth/status").json()["providers"]
    assert providers == {
        "google": {"enabled": True, "client_id": GOOGLE_AUD},
        "apple": {"enabled": True, "services_id": APPLE_SERVICES,
                  "redirect_uri": "https://app.example.test/auth/provider-return"},
    }


def test_a_provider_with_no_audience_is_off(world, published, monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_WEB_CLIENT_ID")
    monkeypatch.delenv("APPLE_SIGNIN_SERVICES_ID")
    monkeypatch.delenv("APPLE_SIGNIN_BUNDLE_IDS")
    providers = world.client.get("/api/auth/status").json()["providers"]
    assert providers["google"]["enabled"] is False and providers["apple"]["enabled"] is False
    for provider in ("google", "apple"):
        assert sign_in(world, provider, token(provider)).status_code == 404
        handoff = world.client.post(f"/api/auth/provider/{provider}/handoff",
                                    json={"id_token": token(provider), "nonce": None, "challenge": challenge_of("v" * 50)})
        assert handoff.status_code == 404
    assert sign_in(world, "facebook", token()).status_code == 404


def test_apple_is_on_with_only_the_bundle_ids(world, published, monkeypatch):
    monkeypatch.delenv("APPLE_SIGNIN_SERVICES_ID")
    who = person(world)
    providers = world.client.get("/api/auth/status").json()["providers"]
    assert providers["apple"]["enabled"] is True
    signed = sign_in(world, "apple", token("apple", email=who.email, aud="com.comicgrader.gradecast"))
    assert signed.status_code == 200, signed.text


# --- the token ------------------------------------------------------------------------------------

def test_a_google_token_links_the_account_with_the_same_verified_email_then_signs_it_in(world, published):
    who = person(world)
    sub = f"g-{uuid4().hex[:8]}"
    signed = sign_in(world, "google", token(sub=sub, email=who.email))
    assert signed.status_code == 200, signed.text
    body = signed.json()
    assert body["user"]["sub"] == who.sub and body["user"]["email"] == who.email
    assert body["access_token"] and body["refresh_token"] and body["token_type"] == "bearer" and body["expires_in"] > 0
    assert signed.headers["cache-control"] == "no-store"
    assert world.client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}).status_code == 200
    [linked] = identities(world, user_id=who.db_id)
    assert (linked.provider, linked.subject, linked.email) == ("google", sub, who.email)
    # The identity, not the email, decides from now on: the token's email may change.
    again = sign_in(world, "google", token(sub=sub, email="changed@example.com", hd=None))
    assert again.status_code == 200 and again.json()["user"]["sub"] == who.sub
    assert len(identities(world, user_id=who.db_id)) == 1
    with world.factory() as db:
        assert db.get(db_models.OAuthIdentity, linked.id).last_used_at is not None


@pytest.mark.parametrize("via_handoff", [False, True], ids=["direct", "handoff"])
def test_verified_third_party_google_email_cannot_link_existing_account(world, published, via_handoff):
    who = person(world)
    id_token = token(email=who.email, verified=True, hd=None)
    if via_handoff:
        secret = verifier()
        started = handoff(world, "google", id_token, secret)
        assert started.status_code == 200
        result = redeem(world, started.json()["code"], secret)
    else:
        result = sign_in(world, "google", id_token)
    assert result.status_code == 403
    assert identities(world, user_id=who.db_id) == []


def test_verified_gmail_links_without_hosted_domain(world, published):
    who = person(world)
    email = f"{who.name}@gmail.com"
    with world.factory() as db:
        db.get(db_models.User, who.db_id).email = email
        db.commit()
    signed = sign_in(world, "google", token(email=email, hd=None))
    assert signed.status_code == 200 and signed.json()["user"]["sub"] == who.sub


@pytest.mark.parametrize("provider", ["google", "apple"])
@pytest.mark.parametrize("via_handoff", [False, True], ids=["direct", "handoff"])
def test_ambiguous_email_cannot_link_either_account(world, published, provider, via_handoff):
    first = person(world)
    second = person(world, first.name.upper())
    assert first.db_id != second.db_id
    assert first.email != second.email and first.email.lower() == second.email.lower()

    id_token = token(provider, email=second.email)
    if via_handoff:
        secret = verifier()
        started = handoff(world, provider, id_token, secret)
        assert started.status_code == 200
        result = redeem(world, started.json()["code"], secret)
    else:
        result = sign_in(world, provider, id_token)

    assert result.status_code == 403
    assert identities(world, user_id=first.db_id) == []
    assert identities(world, user_id=second.db_id) == []


def test_previously_linked_subject_still_signs_in_after_email_collision(world, published):
    first = person(world)
    id_token = token(email=first.email)
    assert sign_in(world, "google", id_token).status_code == 200
    second = person(world, first.name.upper())

    result = sign_in(world, "google", id_token)
    assert result.status_code == 200 and result.json()["user"]["sub"] == first.sub
    assert identities(world, user_id=second.db_id) == []


def test_the_email_is_matched_whatever_its_case(world, published):
    who = person(world)
    signed = sign_in(world, "google", token(email=who.email.upper()))
    assert signed.status_code == 200 and signed.json()["user"]["sub"] == who.sub


def test_google_accepts_both_of_its_issuers_and_its_raw_nonce(world, published):
    who = person(world)
    assert sign_in(world, "google", token(email=who.email, iss="accounts.google.com")).status_code == 200
    assert sign_in(world, "google", token(email=who.email, nonce="raw-nonce-1"), nonce="raw-nonce-1").status_code == 200


def test_an_apple_token_with_a_hashed_nonce_and_a_string_email_verified(world, published):
    who = person(world)
    for aud in (APPLE_SERVICES, "com.comicgrader.gradecast", "com.comicgrader.other"):
        signed = sign_in(world, "apple", token("apple", email=who.email, verified="true", aud=aud,
                                               nonce=sha_hex("apple-raw")), nonce="apple-raw", client_type="ios")
        assert signed.status_code == 200, (aud, signed.text)
        assert signed.json()["user"]["sub"] == who.sub


def test_any_token_failure_is_401_with_one_wording(world, published):
    who = person(world)
    good = dict(email=who.email)
    cases = {
        "wrong audience": sign_in(world, "google", token(aud="someone-else", **good)),
        "apple bundle as google audience": sign_in(world, "google", token(aud="com.comicgrader.gradecast", **good)),
        "google audience on apple": sign_in(world, "apple", token("apple", aud=GOOGLE_AUD, **good)),
        "wrong issuer": sign_in(world, "google", token(iss="https://evil.example.test", **good)),
        "apple issuer on google": sign_in(world, "google", token(iss=ISSUERS["apple"], **good)),
        "google token to apple": sign_in(world, "apple", token("google", aud=APPLE_SERVICES, **good)),
        "expired past the leeway": sign_in(world, "google", token(exp_in=-120, **good)),
        "bad signature": sign_in(world, "google", token(signer="stranger", **good)),
        "unknown kid": sign_in(world, "google", token(kid="stranger", **good)),
        "google nonce mismatch": sign_in(world, "google", token(nonce="n-1", **good), nonce="n-2"),
        "token nonce, none sent": sign_in(world, "google", token(nonce="n-1", **good)),
        "nonce sent, none in token": sign_in(world, "google", token(**good), nonce="n-1"),
        "apple raw nonce in token": sign_in(world, "apple", token("apple", nonce="raw", **good), nonce="raw"),
        "apple nonce mismatch": sign_in(world, "apple", token("apple", nonce=sha_hex("a"), **good), nonce="b"),
        "not a token": sign_in(world, "google", "not.a.token"),
        "unsigned": sign_in(world, "google", jwt.encode({"sub": "x", "aud": GOOGLE_AUD, "iss": ISSUERS["google"],
                                                          "exp": int(time.time()) + 600}, None, algorithm="none")),
        "hmac": sign_in(world, "google", jwt.encode({"sub": "x", "aud": GOOGLE_AUD, "iss": ISSUERS["google"],
                                                       "exp": int(time.time()) + 600, "iat": int(time.time())},
                                                      "k" * 40, algorithm="HS256", headers={"kid": "g-1"})),
        "no subject": sign_in(world, "google", jwt.encode({"aud": GOOGLE_AUD, "iss": ISSUERS["google"], "email": who.email,
                                                             "email_verified": True, "exp": int(time.time()) + 600,
                                                             "iat": int(time.time())},
                                                            KEYS["g-1"], algorithm="RS256", headers={"kid": "g-1"})),
    }
    wrong = {name: (response.status_code, response.text[:200]) for name, response in cases.items()
             if (response.status_code, response.json()) != (401, FAILED)}
    assert wrong == {}
    assert identities(world, user_id=who.db_id) == []


def test_expiry_has_a_minute_of_leeway(world, published):
    who = person(world)
    assert sign_in(world, "google", token(email=who.email, exp_in=-30)).status_code == 200


def test_keys_are_cached_for_an_hour_and_fetched_again_once_on_an_unknown_kid(world, published, monkeypatch):
    from app.services import provider_signin

    who = person(world)
    assert sign_in(world, "google", token(email=who.email)).status_code == 200
    assert sign_in(world, "google", token(email=who.email)).status_code == 200
    assert published.fetches["google"] == 1                            # cached
    published.keys["google"] = ["g-1", "rotated"]                     # Google rotates its keys
    assert sign_in(world, "google", token(email=who.email, kid="rotated")).status_code == 200
    assert published.fetches["google"] == 2                            # one fetch for the unknown kid
    assert sign_in(world, "google", token(email=who.email, kid="stranger")).status_code == 401
    assert published.fetches["google"] == 3                            # once more, then refused
    clock = time.monotonic() + 3601
    monkeypatch.setattr(provider_signin, "_clock", lambda: clock)
    assert sign_in(world, "google", token(email=who.email)).status_code == 200
    assert published.fetches["google"] == 4                            # an hour old: fetched again


def test_the_keys_cannot_be_fetched_is_a_401(world, monkeypatch):
    from app.services import provider_signin

    def down(provider):
        raise provider_signin.httpx.ConnectError("no network")

    monkeypatch.setattr(provider_signin, "_fetch_jwks", down)
    provider_signin._JWKS_CACHE.clear()
    response = sign_in(world, "google", token(email="x@example.com"))
    assert (response.status_code, response.json()) == (401, FAILED)


def test_tokens_are_never_logged(world, published, caplog):
    who = person(world)
    caplog.set_level(logging.DEBUG)
    good, bad = token(email=who.email), token(email=who.email, aud="someone-else")
    assert sign_in(world, "google", good).status_code == 200
    assert sign_in(world, "google", bad).status_code == 401
    assert good not in caplog.text and bad not in caplog.text
    assert good.split(".")[2] not in caplog.text


# --- the account ----------------------------------------------------------------------------------

@pytest.mark.parametrize("provider", ["google", "apple"])
@pytest.mark.parametrize("via_handoff", [False, True], ids=["direct", "handoff"])
def test_pending_registration_requires_password_recovery_before_linking(world, published, provider, via_handoff):
    from app.services import local_auth_service
    from tests.test_accounts import RESET, emailed_token

    email = f"pending-{uuid4().hex}@example.com"
    with world.factory() as db:
        pending = local_auth_service.new_user(db, email, uuid4().hex)
        db.commit()
        user_id, original_hash = pending.id, pending.password_hash

    id_token = token(provider, email=email)
    if via_handoff:
        secret = verifier()
        started = handoff(world, provider, id_token, secret)
        assert started.status_code == 200
        result = redeem(world, started.json()["code"], secret)
    else:
        result = sign_in(world, provider, id_token)

    assert result.status_code == 403
    assert "reset" in result.json()["detail"].lower()
    with world.factory() as db:
        user = db.get(db_models.User, user_id)
        assert user.account_status == "UNCONFIRMED" and user.email_verified is False
        assert user.password_hash == original_hash
        assert db.query(db_models.OAuthIdentity).filter_by(user_id=user_id).count() == 0
        assert db.query(db_models.RefreshToken).filter_by(user_id=user_id).count() == 0

    requested = world.client.post("/api/auth/password-reset/request", json={"email": email})
    assert requested.status_code == 200
    reset = world.client.post("/api/auth/password-reset/confirm", json={
        "token": emailed_token(world, email, RESET), "password": uuid4().hex})
    assert reset.status_code == 200
    signed = sign_in(world, provider, id_token)
    assert signed.status_code == 200
    with world.factory() as db:
        user = db.get(db_models.User, user_id)
        assert user.password_hash != original_hash and user.email_verified
        assert user.sub == signed.json()["user"]["sub"]


def test_an_unverified_email_is_not_linked(world, published):
    who = person(world)
    refused = sign_in(world, "google", token(email=who.email, verified=False))
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "signup_required"
    refused = sign_in(world, "apple", token("apple", email=who.email, verified="false"))
    assert refused.status_code == 409
    assert identities(world, user_id=who.db_id) == []


def test_a_new_person_is_asked_for_an_invite_and_the_terms_then_joins(world, published):
    email = f"new{uuid4().hex[:8]}@example.com"
    sub = f"g-{uuid4().hex[:8]}"
    id_token = token(sub=sub, email=email, given_name="Nora", family_name="Token")
    asked = sign_in(world, "google", id_token)
    assert asked.status_code == 409
    detail = asked.json()["detail"]
    assert detail["code"] == "signup_required" and detail["email"] == email and detail["message"]
    made = invite(world)
    only_code = sign_in(world, "google", id_token, invite_code=made["code"])
    assert only_code.status_code == 409 and only_code.json()["detail"]["code"] == "signup_required"
    wrong_terms = sign_in(world, "google", id_token, **{**signup_fields(world, made["code"]), "accepted_terms_version": "old"})
    assert wrong_terms.status_code == 400 and wrong_terms.json()["detail"]["code"] == "terms_not_accepted"
    bad_code = sign_in(world, "google", id_token, **signup_fields(world, "GC-AAAA-AAAA-AAAA"))
    assert bad_code.status_code == 400 and bad_code.json()["detail"]["code"] == "invite_invalid"
    with world.factory() as db:
        assert db.query(db_models.User).filter_by(email=email).count() == 0
        assert db.get(db_models.InviteCode, made["id"]).used_at is None          # nothing spent so far

    joined = sign_in(world, "google", id_token, training_opt_in=True, **signup_fields(world, made["code"]))
    assert joined.status_code == 200, joined.text
    assert joined.json()["user"]["email"] == email and joined.json()["user"]["email_verified"] is True
    with world.factory() as db:
        user = db.query(db_models.User).filter_by(email=email).one()
        assert (user.account_status, user.email_verified, user.password_hash) == ("CONFIRMED", True, None)
        assert (user.given_name, user.family_name) == ("Nora", "Token")
        assert db.get(db_models.InviteCode, made["id"]).used_by == user.sub
        consents = {(row.kind, row.version, row.granted) for row in db.query(db_models.AccountConsent).filter_by(user_id=user.sub)}
        assert consents == {("terms", LEGAL_VERSIONS["terms"], True), ("privacy", LEGAL_VERSIONS["privacy"], True),
                            ("training", LEGAL_VERSIONS["privacy"], True)}
        user_id = user.id
    assert [(row.provider, row.subject) for row in identities(world, user_id=user_id)] == [("google", sub)]
    assert world.outbox == [] or all(mail.to != email for mail in world.outbox)     # no emailed link
    # No password: password sign-in does not work, the provider does.
    assert world.client.post("/api/auth/login", json={"email": email, "password": "", "client_type": "android"}).status_code in (401, 422)
    assert sign_in(world, "google", id_token).json()["user"]["email"] == email


def test_apple_names_sent_by_the_app_are_kept_for_a_new_account(world, published):
    email = f"apple{uuid4().hex[:8]}@privaterelay.appleid.com"
    joined = sign_in(world, "apple", token("apple", email=email, verified="true"), client_type="ios",
                     given_name="Ada", family_name="Apple", **signup_fields(world, invite(world)["code"]))
    assert joined.status_code == 200, joined.text
    with world.factory() as db:
        user = db.query(db_models.User).filter_by(email=email).one()
        assert (user.given_name, user.family_name) == ("Ada", "Apple")


def test_no_new_accounts_while_sign_up_is_closed_but_linked_ones_still_sign_in(world, published, monkeypatch):
    who = person(world)
    sub = f"g-{uuid4().hex[:8]}"
    assert sign_in(world, "google", token(sub=sub, email=who.email)).status_code == 200
    monkeypatch.setenv("AUTH_REGISTRATION_ENABLED", "false")
    refused = sign_in(world, "google", token(email=f"late{uuid4().hex[:6]}@example.com"),
                      **signup_fields(world, invite(world)["code"]))
    assert (refused.status_code, refused.json()) == (403, CLOSED)
    refused = sign_in(world, "google", token(email=f"late{uuid4().hex[:6]}@example.com"))
    assert (refused.status_code, refused.json()) == (403, CLOSED)
    assert sign_in(world, "google", token(sub=sub, email=who.email)).status_code == 200
    other = person(world)           # linking an existing account is not sign-up
    assert sign_in(world, "google", token(email=other.email)).status_code == 200


def test_a_disabled_account_is_refused(world, published):
    who = person(world)
    sub = f"g-{uuid4().hex[:8]}"
    assert sign_in(world, "google", token(sub=sub, email=who.email)).status_code == 200
    with world.factory() as db:
        db.get(db_models.User, who.db_id).enabled = False
        db.commit()
    assert sign_in(world, "google", token(sub=sub, email=who.email)).status_code == 403
    other = person(world)
    with world.factory() as db:
        db.get(db_models.User, other.db_id).enabled = False
        db.commit()
    assert sign_in(world, "google", token(email=other.email)).status_code == 403
    assert identities(world, user_id=other.db_id) == []


def test_the_web_gets_the_refresh_token_as_a_cookie(world, published):
    who = person(world)
    signed = sign_in(world, "google", token(email=who.email), client_type="web")
    assert signed.status_code == 200 and signed.json()["refresh_token"] is None
    cookie = signed.headers["set-cookie"]
    assert cookie.startswith("cg_refresh=") and "HttpOnly" in cookie and "Path=/api/auth" in cookie


def test_the_device_id_is_kept_with_the_refresh_token(world, published):
    who = person(world)
    signed = sign_in(world, "google", token(email=who.email))
    from app.services import local_auth_service

    stored = local_auth_service.verify_refresh_token(signed.json()["refresh_token"])
    assert stored.device_id == "phone-1"


# --- the browser hand-off -------------------------------------------------------------------------

def handoff(world, provider, id_token, verifier, nonce=None):
    return world.client.post(f"/api/auth/provider/{provider}/handoff",
                             json={"id_token": id_token, "nonce": nonce, "challenge": challenge_of(verifier)})


def redeem(world, code, verifier, client_type="android", **more):
    return world.client.post("/api/auth/provider/redeem", json={
        "code": code, "verifier": verifier, "device_id": "phone-2", "client_type": client_type, **more})


def verifier():
    return base64.urlsafe_b64encode(uuid4().bytes + uuid4().bytes).rstrip(b"=").decode()  # 43 characters


def test_a_hand_off_code_is_redeemed_once_with_the_right_verifier(world, published):
    who = person(world)
    secret = verifier()
    started = handoff(world, "apple", token("apple", email=who.email, nonce=sha_hex("n")), secret, nonce="n")
    assert started.status_code == 200, started.text
    code = started.json()["code"]
    assert started.headers["cache-control"] == "no-store"
    with world.factory() as db:
        stored = db.query(db_models.OAuthHandoff).all()
        assert all(code not in (item.code_hash or "") for item in stored)
        assert any(item.code_hash == hashlib.sha256(code.encode()).hexdigest() for item in stored)
    wrong = redeem(world, code, verifier())
    assert (wrong.status_code, wrong.json()) == (401, FAILED)
    signed = redeem(world, code, secret)
    assert signed.status_code == 200, signed.text
    assert signed.json()["user"]["sub"] == who.sub and signed.json()["refresh_token"]
    again = redeem(world, code, secret)
    assert (again.status_code, again.json()) == (401, FAILED)
    assert [row.provider for row in identities(world, user_id=who.db_id)] == ["apple"]


def test_a_hand_off_for_google_and_for_the_web(world, published):
    who = person(world)
    secret = verifier()
    code = handoff(world, "google", token(email=who.email), secret).json()["code"]
    signed = redeem(world, code, secret, client_type="web")
    assert signed.status_code == 200 and signed.json()["refresh_token"] is None
    assert signed.headers["set-cookie"].startswith("cg_refresh=")


def test_a_hand_off_needs_a_good_token(world, published):
    response = handoff(world, "google", token(email="x@example.com", aud="someone-else"), verifier())
    assert (response.status_code, response.json()) == (401, FAILED)
    response = handoff(world, "apple", token("apple", nonce=sha_hex("a")), verifier(), nonce="b")
    assert (response.status_code, response.json()) == (401, FAILED)
    bad = world.client.post("/api/auth/provider/google/handoff",
                            json={"id_token": token(), "nonce": None, "challenge": "short"})
    assert bad.status_code == 422


def test_an_unknown_or_expired_code_is_refused(world, published):
    from datetime import datetime, timedelta, timezone

    who = person(world)
    assert redeem(world, "no-such-code", verifier()).status_code == 401
    secret = verifier()
    code = handoff(world, "google", token(email=who.email), secret).json()["code"]
    with world.factory() as db:
        row = db.get(db_models.OAuthHandoff, hashlib.sha256(code.encode()).hexdigest())
        assert row.expires_at is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    expired = redeem(world, code, secret)
    assert (expired.status_code, expired.json()) == (401, FAILED)


def test_a_hand_off_lasts_five_minutes(world, published):
    from datetime import datetime, timedelta, timezone

    from app.services.local_auth_service import as_utc

    who = person(world)
    code = handoff(world, "google", token(email=who.email), verifier()).json()["code"]
    with world.factory() as db:
        row = db.get(db_models.OAuthHandoff, hashlib.sha256(code.encode()).hexdigest())
        left = as_utc(row.expires_at) - datetime.now(timezone.utc)
        assert timedelta(minutes=4) < left <= timedelta(minutes=5)


def test_signup_required_does_not_use_up_the_code(world, published):
    email = f"handoff{uuid4().hex[:8]}@example.com"
    secret = verifier()
    code = handoff(world, "google", token(email=email, given_name="Hana"), secret).json()["code"]
    asked = redeem(world, code, secret)
    assert asked.status_code == 409
    assert asked.json()["detail"]["code"] == "signup_required" and asked.json()["detail"]["email"] == email
    joined = redeem(world, code, secret, **signup_fields(world, invite(world)["code"]))
    assert joined.status_code == 200, joined.text
    assert joined.json()["user"]["email"] == email
    with world.factory() as db:
        assert db.query(db_models.User).filter_by(email=email).one().given_name == "Hana"
    assert redeem(world, code, secret).status_code == 401


# --- deletion -------------------------------------------------------------------------------------

@pytest.mark.parametrize("via_handoff", [False, True], ids=["direct", "handoff"])
def test_apple_revocation_can_be_retried_before_deleting_account(world, published, monkeypatch, tmp_path, via_handoff):
    from app.services.capture_intake import _opaque_user_key
    import httpx
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    who = SimpleNamespace(email=f"apple-{uuid4().hex}@example.com") if via_handoff else person(world)
    client_id = APPLE_SERVICES if via_handoff else APPLE_BUNDLES.split(",")[0]
    subject = f"apple-{uuid4().hex}"
    id_token = token("apple", sub=subject, email=who.email, aud=client_id)
    monkeypatch.setenv("PROVIDER_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    signing_key = ec.generate_private_key(ec.SECP256R1())
    key = signing_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    monkeypatch.setenv("APPLE_SIGNIN_PRIVATE_KEY", key.decode())
    monkeypatch.setenv("APPLE_SIGNIN_KEY_ID", "test-key")
    monkeypatch.setenv("APPLE_SIGNIN_TEAM_ID", "test-team")
    calls = []

    def apple(url, *, data, timeout):
        calls.append(url)
        assert data["client_id"] == client_id
        secret_claims = jwt.decode(data["client_secret"], signing_key.public_key(), algorithms=["ES256"],
                                   issuer="test-team", audience="https://appleid.apple.com")
        assert secret_claims["sub"] == client_id
        if url.endswith("/token"):
            expected_redirect = "https://app.example.test/auth/provider-return" if via_handoff else None
            assert data.get("redirect_uri") == expected_redirect
            assert data["code"] == "test-authorization-code"
            return httpx.Response(200, json={"refresh_token": "test-refresh", "id_token": id_token})
        assert url == "https://appleid.apple.com/auth/revoke"
        assert data["token"] == "test-refresh" and data["token_type_hint"] == "refresh_token"
        return httpx.Response(503 if calls.count(url) == 1 else 200)

    monkeypatch.setattr(httpx, "post", apple)
    if via_handoff:
        secret = verifier()
        started = world.client.post("/api/auth/provider/apple/handoff", json={
            "id_token": id_token, "authorization_code": "test-authorization-code", "challenge": challenge_of(secret)})
        assert started.status_code == 200
        code = started.json()["code"]
        with world.factory() as db:
            saved = db.get(db_models.OAuthHandoff, sha_hex(code)).apple_authorization
            assert saved and "test-authorization-code" not in saved
        assert redeem(world, code, secret).status_code == 409
        assert calls == []
        signed = redeem(world, code, secret, **signup_fields(world, invite(world)["code"]))
        assert signed.status_code == 200
        who.token = signed.json()["access_token"]
        with world.factory() as db:
            who.db_id = db.query(db_models.User).filter_by(email=who.email).one().id
            assert db.get(db_models.OAuthHandoff, sha_hex(code)).apple_authorization is None
    else:
        signed = sign_in(world, "apple", id_token, authorization_code="test-authorization-code")
    assert signed.status_code == 200

    photo = tmp_path / "photo"
    photo.write_bytes(b"fixture")
    owner_sub = signed.json()["user"]["sub"]
    photo_key = f"users/{_opaque_user_key(owner_sub)}/photo"
    world.store.put_immutable(photo, photo_key, sha_hex("fixture"), 7, "image/jpeg")

    def delete():
        proof = {"confirm": "DELETE"} if via_handoff else {"password": "correct horse"}
        return world.call(who, "POST", "/api/auth/delete-account", json=proof)

    assert delete().status_code == 503
    assert world.store.exists(photo_key)
    [identity] = identities(world, user_id=who.db_id)
    assert identity.apple_grants and "test-refresh" not in identity.apple_grants
    assert world.call(who, "GET", "/api/auth/me").status_code == 200
    assert delete().status_code == 200
    assert not world.store.exists(photo_key)
    assert identities(world, user_id=who.db_id) == []
    assert calls == ["https://appleid.apple.com/auth/token", "https://appleid.apple.com/auth/revoke",
                     "https://appleid.apple.com/auth/revoke"]


def test_deleting_account_removes_only_its_oauth_handoffs(world, published):
    owner, other = person(world), person(world)
    a, b = uuid4().hex, uuid4().hex
    for account, provider, subject in ((owner, "google", a), (owner, "apple", b),
                                       (other, "google", b), (other, "apple", a)):
        assert sign_in(world, provider, token(provider, sub=subject, email=account.email)).status_code == 200

    secret = verifier()

    def issue(provider, subject, email):
        result = handoff(world, provider, token(provider, sub=subject, email=email), secret)
        assert result.status_code == 200
        return result.json()["code"]

    used = issue("google", a, None)
    assert redeem(world, used, secret).status_code == 200
    pending = issue("apple", b, "changed@example.com")
    others = [issue("google", b, owner.email), issue("apple", a, owner.email)]
    unlinked = issue("google", uuid4().hex, owner.email)
    deleted = world.call(owner, "POST", "/api/auth/delete-account", json={"password": "correct horse"})
    assert deleted.status_code == 200
    with world.factory() as db:
        for code in (used, pending):
            assert db.get(db_models.OAuthHandoff, sha_hex(code)) is None
        for code in [*others, unlinked]:
            assert db.get(db_models.OAuthHandoff, sha_hex(code)).used_at is None
    assert redeem(world, pending, secret).status_code == 401
    for code in others:
        result = redeem(world, code, secret)
        assert result.status_code == 200 and result.json()["user"]["sub"] == other.sub


def test_deleting_an_account_removes_its_identities(world, published):
    who = person(world)
    assert sign_in(world, "google", token(email=who.email)).status_code == 200
    assert sign_in(world, "apple", token("apple", email=who.email)).status_code == 200
    assert len(identities(world, user_id=who.db_id)) == 2
    gone = world.call(who, "POST", "/api/auth/delete-account", json={"password": "correct horse"})
    assert gone.status_code == 200, gone.text
    assert "Apple Account settings" in gone.json()["message"]
    assert identities(world, user_id=who.db_id) == []
    foreign = db_models.OAuthIdentity.__table__.c.user_id.foreign_keys
    assert [(key.target_fullname, key.ondelete) for key in foreign] == [("users.id", "CASCADE")]


# An account made through Google or Apple has no password; it must still be able to delete itself in
# the app (an App Store requirement). It confirms by typing DELETE instead.

def provider_account(world):
    """A new account made through Google: it has no password."""
    email = f"nopw{uuid4().hex[:8]}@example.com"
    joined = sign_in(world, "google", token(email=email), **signup_fields(world, invite(world)["code"]))
    assert joined.status_code == 200, joined.text
    with world.factory() as db:
        db_id = db.query(db_models.User).filter_by(email=email).one().id
    return SimpleNamespace(email=email, db_id=db_id, token=joined.json()["access_token"])


def test_me_says_whether_the_account_has_a_password(world, published):
    who = person(world)
    assert world.call(who, "GET", "/api/auth/me").json()["has_password"] is True
    nopw = provider_account(world)
    assert world.call(nopw, "GET", "/api/auth/me").json()["has_password"] is False


def test_an_account_with_a_password_still_needs_it_to_delete(world, published):
    who = person(world)
    for body in ({"confirm": "DELETE"}, {"password": "wrong", "confirm": "DELETE"}, {}):
        refused = world.call(who, "POST", "/api/auth/delete-account", json=body)
        assert refused.status_code == 401, (body, refused.status_code, refused.text)
        assert refused.json()["detail"]["code"] == "wrong_password"
        assert world.call(who, "GET", "/api/auth/me").status_code == 200
    gone = world.call(who, "POST", "/api/auth/delete-account", json={"password": "correct horse"})
    assert gone.status_code == 200, gone.text


def test_an_account_without_a_password_deletes_by_typing_delete(world, published):
    nopw = provider_account(world)
    assert len(identities(world, user_id=nopw.db_id)) == 1
    for body in ({}, {"confirm": "delete"}, {"confirm": "DELETE "}, {"password": "anything"}):
        refused = world.call(nopw, "POST", "/api/auth/delete-account", json=body)
        assert (refused.status_code, refused.json()) == (400, {"detail": "Type DELETE to confirm."}), (body, refused.text)
    assert world.call(nopw, "GET", "/api/auth/me").status_code == 200
    gone = world.call(nopw, "POST", "/api/auth/delete-account", json={"confirm": "DELETE"})
    assert gone.status_code == 200, gone.text
    assert identities(world, user_id=nopw.db_id) == []
    with world.factory() as db:
        assert db.query(db_models.User).filter_by(email=nopw.email).count() == 0
    assert world.call(nopw, "GET", "/api/auth/me").status_code == 401


# --- storage --------------------------------------------------------------------------------------

def test_the_migration_makes_the_tables_the_code_expects(tmp_path):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    path = Path(__file__).resolve().parents[1] / "migrations/versions/040_oauth_identities.py"
    spec = importlib.util.spec_from_file_location("oauth_identities_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert (migration.revision, migration.down_revision) == ("040_oauth_identities", "039_market_values")
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE users (id CHAR(32) PRIMARY KEY)")
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()
        connection.exec_driver_sql("INSERT INTO oauth_handoffs (code_hash, provider, subject, challenge, expires_at) "
                                   "VALUES ('legacy', 'google', 'sub', 'challenge', CURRENT_TIMESTAMP)")
        path = path.with_name("041_google_handoff_hd.py")
        spec = importlib.util.spec_from_file_location("google_handoff_hd_migration", path)
        hd_migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hd_migration)
        hd_migration.op = migration.op
        hd_migration.upgrade()
        assert connection.exec_driver_sql("SELECT google_hosted_domain_present FROM oauth_handoffs").scalar_one() == 0
        path = path.with_name("042_apple_revocation.py")
        spec = importlib.util.spec_from_file_location("apple_revocation_migration", path)
        apple_migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(apple_migration)
        apple_migration.op = migration.op
        apple_migration.upgrade()
        assert connection.exec_driver_sql("SELECT apple_authorization FROM oauth_handoffs").scalar_one() is None
        found = inspect(connection)
        for table, model in (("oauth_identities", db_models.OAuthIdentity), ("oauth_handoffs", db_models.OAuthHandoff)):
            assert {column["name"] for column in found.get_columns(table)} == set(model.__table__.columns.keys())
        unique = {tuple(item["column_names"]) for item in found.get_unique_constraints("oauth_identities")}
        unique |= {tuple(item["column_names"]) for item in found.get_indexes("oauth_identities") if item.get("unique")}
        assert ("provider", "subject") in unique
        [key] = found.get_foreign_keys("oauth_identities")
        assert (key["referred_table"], key["options"].get("ondelete")) == ("users", "CASCADE")
        apple_migration.downgrade()
        hd_migration.downgrade()
        migration.downgrade()
        assert inspect(connection).get_table_names() == ["users"]


# 15 Nov evening: Kayla's Apple sign-up was refused at the invite step and the live log had nothing (refusals were
# logged at INFO, or not at all). Every refused provider sign-in is now a WARNING naming the provider, the status and
# the reason, and never the token or the invite code.
def test_refused_sign_ins_are_logged_with_their_reason_and_nothing_secret(world, published, caplog):
    caplog.set_level(logging.WARNING)
    email = f"new{uuid4().hex[:8]}@example.com"
    id_token = token("apple", sub=f"a-{uuid4().hex[:8]}", email=email)
    bad_code = "GC-AAAA-AAAA-AAAA"
    assert sign_in(world, "apple", id_token, **signup_fields(world, bad_code)).status_code == 400
    expired = token("apple", email=email, exp_in=-3600)
    assert sign_in(world, "apple", expired).status_code == 401
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("apple" in w and "400" in w and "invite_invalid" in w for w in warnings), warnings
    assert any("apple" in w and "401" in w and "Expired" in w for w in warnings), warnings
    for secret in (id_token, expired, bad_code, "AAAAAAAAAAAA", email):
        assert secret not in caplog.text

"""Sign in with Google and Apple: the server side (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls").

- **The token.** An ID token is checked against the provider's published keys (RS256 only), its
  issuer, its audience (our client ids from the settings), its expiry with a minute of leeway and,
  when it carries a ``nonce``, that it matches the raw nonce the app sent (Apple: the sha256 hex of
  it; Google: the raw nonce itself). A nonce the app sent that the token does not carry also fails.
  The keys are cached for an hour and fetched again once when a token names a key we do not have.
  Every failure is the same 401; the reason is logged by kind only, never the token.
- **The account.** In order: a linked identity ``(provider, subject)`` signs in as its account; else
  a pending local registration must recover its password first. An eligible account with the same
  verified email is linked once (Google requires Gmail or a signed hosted-domain claim) and signs in.
  New accounts require open sign-up, an invite code and the current terms and privacy versions, checked as ``/register`` checks them. Without them: 409
  ``signup_required`` so the app can ask and send the same request again.
- **The hand-off.** For a provider the phone cannot use natively (Apple on Android, Google on iPhone)
  a web page verifies the token and gets a one-time code bound to the app's challenge
  (``base64url(sha256(verifier))``). The code is stored hashed for five minutes and redeemed once
  with the verifier; a 409 ``signup_required`` does not use it up.

Settings (environment): ``GOOGLE_OAUTH_WEB_CLIENT_ID``, ``APPLE_SIGNIN_SERVICES_ID``,
``APPLE_SIGNIN_BUNDLE_IDS`` (comma list), ``APP_BASE_URL``. A provider with no audience is off.
"""
import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

import httpx
import jwt
from fastapi import HTTPException
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_policy import auth_strict_enabled, env_bool
from app.models.db_models import OAuthHandoff, OAuthIdentity, User
from app.services import accounts, apple_grants, local_auth_service
from app.services.local_auth_service import as_utc

logger = logging.getLogger(__name__)

PROVIDERS = ("google", "apple")
JWKS_URLS = {"google": "https://www.googleapis.com/oauth2/v3/certs",
             "apple": "https://appleid.apple.com/auth/keys"}
ISSUERS = {"google": ("accounts.google.com", "https://accounts.google.com"),
           "apple": ("https://appleid.apple.com",)}
JWKS_TTL_SECONDS = 3600
LEEWAY_SECONDS = 60
HANDOFF_MINUTES = 5
FETCH_TIMEOUT_SECONDS = 5.0

USE_EXISTING_SIGNIN = "Use your existing sign-in method for this account."
TOKEN_FAILED = "That sign-in could not be checked. Try again."
SIGNUP_CLOSED = "New accounts are not open yet."
SIGNUP_REQUIRED = "Enter your invite code and accept the Terms of Use and Privacy Notice to create your account."

_clock = time.monotonic
# provider -> (fetched at, {kid: public key})
_JWKS_CACHE: dict = {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def token_failed() -> HTTPException:
    return HTTPException(status_code=401, detail=TOKEN_FAILED)


def not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


# --- settings -------------------------------------------------------------------------------------

def audiences(provider: str) -> list[str]:
    """The client ids a token for this provider may be issued to. Empty: the provider is off."""
    if provider == "google":
        values = [os.getenv("GOOGLE_OAUTH_WEB_CLIENT_ID", "")]
    elif provider == "apple":
        values = [os.getenv("APPLE_SIGNIN_SERVICES_ID", ""), *os.getenv("APPLE_SIGNIN_BUNDLE_IDS", "").split(",")]
    else:
        return []
    return [value.strip() for value in values if value and value.strip()]


def enabled(provider: str) -> bool:
    return bool(audiences(provider))


def require_enabled(provider: str) -> None:
    if provider not in PROVIDERS or not enabled(provider):
        raise not_found()


def status_block() -> dict:
    """``providers`` for ``GET /api/auth/status``: what the apps need to start a sign-in."""
    google_id = (os.getenv("GOOGLE_OAUTH_WEB_CLIENT_ID") or "").strip() or None
    services_id = (os.getenv("APPLE_SIGNIN_SERVICES_ID") or "").strip() or None
    origin = accounts.web_app_origin()
    return {
        "google": {"enabled": enabled("google"), "client_id": google_id},
        "apple": {"enabled": enabled("apple"), "services_id": services_id,
                  "redirect_uri": f"{origin}/auth/provider-return" if origin else None},
    }


# --- the provider's keys --------------------------------------------------------------------------

def _fetch_jwks(provider: str) -> dict:
    response = httpx.get(JWKS_URLS[provider], timeout=FETCH_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()


def _load_keys(provider: str) -> dict:
    keys = {}
    for item in (_fetch_jwks(provider) or {}).get("keys", []):
        if item.get("kty") != "RSA" or not item.get("kid") or item.get("use", "sig") != "sig":
            continue
        try:
            keys[item["kid"]] = jwt.PyJWK(item, algorithm="RS256").key
        except jwt.PyJWTError:
            continue
    _JWKS_CACHE[provider] = (_clock(), keys)
    return keys


def _signing_key(provider: str, kid: str):
    """The provider's public key ``kid``: from the cache while it is under an hour old; fetched again
    once when the cache is old or does not have it."""
    cached = _JWKS_CACHE.get(provider)
    if cached is not None and _clock() - cached[0] < JWKS_TTL_SECONDS and kid in cached[1]:
        return cached[1][kid]
    return _load_keys(provider).get(kid)


# --- the token ------------------------------------------------------------------------------------

@dataclass
class Claims:
    """What a verified token says about the person."""

    provider: str
    subject: str
    email: Optional[str]
    email_verified: bool
    given_name: Optional[str] = None
    family_name: Optional[str] = None
    google_hosted_domain_present: bool = False
    apple_client_id: Optional[str] = None


def _truthy(value) -> bool:
    """Apple's ``email_verified`` may be the string "true"."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _nonce_ok(provider: str, in_token, raw: Optional[str]) -> bool:
    if in_token is None:
        return raw is None
    if raw is None or not isinstance(in_token, str):
        return False
    expected = hashlib.sha256(raw.encode()).hexdigest() if provider == "apple" else raw
    return hmac.compare_digest(in_token.encode(), expected.encode())


def verified_payload(provider, id_token, audience):
    header = jwt.get_unverified_header(id_token)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
        raise jwt.InvalidTokenError("unexpected header")
    key = _signing_key(provider, kid)
    if key is None:
        raise jwt.InvalidTokenError("unknown signing key")
    return jwt.decode(
        id_token, key, algorithms=["RS256"], audience=audience, issuer=list(ISSUERS[provider]),
        leeway=LEEWAY_SECONDS, options={"require": ["exp", "iat", "iss", "aud", "sub"]})


def verify_id_token(provider: str, id_token: str, nonce: Optional[str]) -> Claims:
    """Check a provider's ID token. Any failure is the same 401; the token itself is never logged."""
    require_enabled(provider)
    try:
        claims = verified_payload(provider, id_token, audiences(provider))
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            raise jwt.InvalidTokenError("no subject")
        if not _nonce_ok(provider, claims.get("nonce"), nonce):
            raise jwt.InvalidTokenError("nonce mismatch")
    except HTTPException:
        raise
    except Exception as exc:       # a bad token, or the keys could not be fetched: the same answer
        logger.warning("Provider sign-in refused (%s): 401 %s", provider, type(exc).__name__)
        raise token_failed() from None
    email = claims.get("email")
    email = email.strip() if isinstance(email, str) and email.strip() else None
    text = lambda name: (claims.get(name) or None) if isinstance(claims.get(name), str) else None
    return Claims(provider=provider, subject=subject, email=email, email_verified=_truthy(claims.get("email_verified")),
                  given_name=text("given_name"), family_name=text("family_name"),
                  apple_client_id=claims["aud"] if provider == "apple" and isinstance(claims["aud"], str) else None,
                  google_hosted_domain_present=provider == "google" and bool((text("hd") or "").strip()))


# --- the account ----------------------------------------------------------------------------------

@dataclass
class SignUp:
    """What the app sends for a new account (all optional: without them the answer is 409)."""

    invite_code: Optional[str] = None
    accepted_terms_version: Optional[str] = None
    accepted_privacy_version: Optional[str] = None
    training_opt_in: Optional[bool] = None
    given_name: Optional[str] = None
    family_name: Optional[str] = None


def _refuse_if_off(user: User) -> None:
    if not user.enabled or (auth_strict_enabled() and user.account_status != "CONFIRMED"):
        raise HTTPException(status_code=403, detail="This account is disabled.")


def _new_account(db: Session, claims: Claims, signup: SignUp) -> User:
    """A new account for a provider identity: verified at once, no password. Sign-up must be open and
    the invite code and the terms are checked as ``/register`` checks them."""
    from app.services import consent

    if not env_bool("AUTH_REGISTRATION_ENABLED", True):
        raise HTTPException(status_code=403, detail=SIGNUP_CLOSED)
    if not (signup.invite_code and signup.accepted_terms_version and signup.accepted_privacy_version):
        raise HTTPException(status_code=409, detail={"code": "signup_required", "message": SIGNUP_REQUIRED,
                                                     "email": claims.email})
    if not consent.ready():
        raise accounts.refusal(503, "signup_not_configured", "Sign-up is not set up yet.")
    current = accounts.check_accepted_terms(signup.accepted_terms_version, signup.accepted_privacy_version)
    if not claims.email:
        raise accounts.refusal(400, "email_missing",
                               "That sign-in did not share an email address. Allow it, or sign up with an email.")
    invite = accounts.usable_invite(db, signup.invite_code)
    if db.query(User.id).filter(func.lower(User.email) == claims.email.lower()).first() is not None:
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(sub=str(uuid4()), email=claims.email,
                given_name=(signup.given_name or claims.given_name or None),
                family_name=(signup.family_name or claims.family_name or None),
                password_hash=None, email_verified=claims.email_verified, account_status="CONFIRMED", enabled=True)
    db.add(user)
    db.flush()
    accounts.spend_invite(db, invite, user, current, bool(signup.training_opt_in))
    return user


def _resolve_account(db: Session, claims: Claims, signup: SignUp) -> User:
    """Find, link or create the account for a verified identity, in ``db``; the caller commits."""
    now = _now()
    identity = db.query(OAuthIdentity).filter(
        OAuthIdentity.provider == claims.provider, OAuthIdentity.subject == claims.subject).first()
    if identity is not None:
        user = db.query(User).filter(User.id == identity.user_id).with_for_update().first()
        if user is None:                 # cannot happen with the foreign key; refuse rather than guess
            raise token_failed()
        _refuse_if_off(user)
        identity.last_used_at = now
        return user
    user = None
    if claims.email and claims.email_verified:
        matches = db.query(User).filter(func.lower(User.email) == claims.email.lower()).limit(2).with_for_update().all()
        if len(matches) > 1:
            raise HTTPException(status_code=403, detail=USE_EXISTING_SIGNIN)
        if matches:
            user = matches[0]
    if user is not None:
        if not user.enabled:
            raise HTTPException(status_code=403, detail="This account is disabled.")
        if (claims.provider == "google" and not claims.email.lower().endswith("@gmail.com")
                and not claims.google_hosted_domain_present):
            raise HTTPException(status_code=403, detail=USE_EXISTING_SIGNIN)
        if user.account_status == "UNCONFIRMED":
            raise HTTPException(status_code=403, detail="Reset your password by email before linking this sign-in.")
        _refuse_if_off(user)
    else:
        user = _new_account(db, claims, signup)
    db.add(OAuthIdentity(user_id=user.id, provider=claims.provider, subject=claims.subject, email=claims.email,
                         created_at=now, last_used_at=now))
    db.flush()
    return user


def _signed_in(db: Session, user: User, device_id: Optional[str]) -> dict:
    user.last_login_at = _now()
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return local_auth_service.issue_tokens(user, device_id)


def sign_in(claims: Claims, device_id: Optional[str], signup: SignUp, authorization_code=None) -> dict:
    """The answer of ``POST /api/auth/provider/{provider}``: as password sign-in's."""
    for attempt in range(2):
        try:
            with local_auth_service.get_db_session() as db:
                user = _resolve_account(db, claims, signup)
                if authorization_code:
                    if not claims.apple_client_id:
                        raise token_failed()
                    apple_grants.capture(db, user, claims.subject, claims.apple_client_id, authorization_code)
                return _signed_in(db, user, device_id)
        except IntegrityError:          # the same identity was linked by a request running alongside
            if attempt:
                raise token_failed() from None
    raise token_failed()


# --- the browser hand-off -------------------------------------------------------------------------

def challenge_of(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def start_handoff(claims: Claims, challenge: str, authorization_code=None) -> str:
    """Keep the verified claims with the app's challenge for five minutes. Returns the one-time code,
    which is not stored (only its hash is)."""
    if authorization_code and not claims.apple_client_id:
        raise token_failed()
    sealed_code = apple_grants.seal([claims.apple_client_id, authorization_code]) if authorization_code else None
    code = secrets.token_urlsafe(32)
    now = _now()
    with local_auth_service.get_db_session() as db:
        # Serialize issuance for an already-linked identity with deletion of its account.
        db.query(User.id).join(OAuthIdentity, OAuthIdentity.user_id == User.id).filter(
            OAuthIdentity.provider == claims.provider, OAuthIdentity.subject == claims.subject
        ).with_for_update(read=True, of=User).first()
        db.query(OAuthHandoff).filter(OAuthHandoff.expires_at < now - timedelta(hours=1)).delete(
            synchronize_session=False)
        db.add(OAuthHandoff(code_hash=local_auth_service.hash_token(code), provider=claims.provider,
                            subject=claims.subject, email=claims.email, email_verified=claims.email_verified,
                            apple_authorization=sealed_code, google_hosted_domain_present=claims.google_hosted_domain_present,
                            given_name=claims.given_name, family_name=claims.family_name, challenge=challenge,
                            expires_at=now + timedelta(minutes=HANDOFF_MINUTES)))
        db.commit()
    return code


def redeem(code: str, verifier: str, device_id: Optional[str], signup: SignUp) -> dict:
    """Exchange a hand-off code and its verifier for a sign-in. A sign-in uses the code up; a 409
    ``signup_required`` (or any other refusal) does not."""
    with local_auth_service.get_db_session() as db:
        now = _now()
        row = db.get(OAuthHandoff, local_auth_service.hash_token(code))
        if (row is None or row.used_at is not None or as_utc(row.expires_at) <= now
                or not hmac.compare_digest(challenge_of(verifier).encode(), (row.challenge or "").encode())):
            raise token_failed()
        require_enabled(row.provider)
        claims = Claims(provider=row.provider, subject=row.subject, email=row.email,
                        email_verified=bool(row.email_verified), given_name=row.given_name, family_name=row.family_name,
                        google_hosted_domain_present=row.google_hosted_domain_present)
        code_hash = row.code_hash
        sealed_code = row.apple_authorization
        user = _resolve_account(db, claims, signup)
        used = db.execute(
            update(OAuthHandoff).where(OAuthHandoff.code_hash == code_hash, OAuthHandoff.used_at.is_(None))
            .values(used_at=now, apple_authorization=None).execution_options(synchronize_session=False)).rowcount
        if used != 1:                   # redeemed by another request in the meantime
            db.rollback()
            raise token_failed()
        if sealed_code:
            client_id, authorization_code = apple_grants.unseal(sealed_code)
            apple_grants.capture(db, user, claims.subject, client_id, authorization_code)
        return _signed_in(db, user, device_id)

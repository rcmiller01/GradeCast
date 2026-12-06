"""Keep revocable Sign in with Apple credentials encrypted until account deletion."""
import json
import os
import time

import httpx
import jwt
from cryptography.fernet import InvalidToken
from fastapi import HTTPException

from app.models.db_models import OAuthIdentity
from app.services.own_key import _vault

APPLE = "https://appleid.apple.com"


def seal(value):
    return _vault().encrypt(json.dumps(value).encode()).decode()


def unseal(value):
    try:
        return json.loads(_vault().decrypt(value.encode()))
    except InvalidToken:
        raise HTTPException(503, "Stored Apple credentials could not be opened. Try again later.") from None


def _post(endpoint, client_id, fields):
    try:
        now = int(time.time())
        secret = jwt.encode(
            {"iss": os.environ["APPLE_SIGNIN_TEAM_ID"], "iat": now, "exp": now + 300,
             "aud": APPLE, "sub": client_id},
            os.environ["APPLE_SIGNIN_PRIVATE_KEY"].replace("\\n", "\n"), algorithm="ES256",
            headers={"kid": os.environ["APPLE_SIGNIN_KEY_ID"]})
        return httpx.post(f"{APPLE}/auth/{endpoint}", timeout=5.0,
                          data={"client_id": client_id, "client_secret": secret, **fields})
    except (KeyError, ValueError, TypeError, jwt.PyJWTError, httpx.HTTPError):
        raise HTTPException(503, "Apple authorization is unavailable. Try again later.") from None


def capture(db, user, subject, client_id, code):
    from app.services import accounts, provider_signin

    identity = db.query(OAuthIdentity).filter_by(user_id=user.id, provider="apple", subject=subject).one()
    # Another sign-in may have saved a grant while this transaction waited for the user lock.
    db.refresh(identity, attribute_names=["apple_grants"])
    # Check access to the vault before consuming Apple's single-use code.
    grants = unseal(identity.apple_grants) if identity.apple_grants else {}
    vault = _vault()
    fields = {"grant_type": "authorization_code", "code": code}
    if client_id == os.getenv("APPLE_SIGNIN_SERVICES_ID"):
        fields["redirect_uri"] = f"{accounts.web_app_origin()}/auth/provider-return"
    response = _post("token", client_id, fields)
    if response.status_code != 200:
        raise HTTPException(503, "Apple authorization could not be saved. Start Apple sign-in again.")
    try:
        data = response.json()
        refresh = data["refresh_token"]
        claims = provider_signin.verified_payload("apple", data["id_token"], client_id)
        if claims["sub"] != subject or not isinstance(refresh, str) or not refresh:
            raise ValueError
    except httpx.HTTPError:
        raise HTTPException(503, "Apple verification is unavailable. Start Apple sign-in again.") from None
    except (KeyError, TypeError, ValueError, jwt.PyJWTError):
        raise provider_signin.token_failed() from None
    tokens = grants.setdefault(client_id, [])
    if refresh not in tokens:
        tokens.append(refresh)
        identity.apple_grants = vault.encrypt(json.dumps(grants).encode()).decode()


def revoke_for_account(db, user_id):
    """Return whether a legacy identity needs manual revocation. Apple accepts repeat revocations."""
    manual = False
    for identity in db.query(OAuthIdentity).filter_by(user_id=user_id, provider="apple"):
        if not identity.apple_grants:
            manual = True
            continue
        for client_id, tokens in unseal(identity.apple_grants).items():
            for token in tokens:
                response = _post("revoke", client_id, {"token": token, "token_type_hint": "refresh_token"})
                if response.status_code != 200:
                    raise HTTPException(503, "Apple revocation did not finish. Please retry account deletion.")
    return manual

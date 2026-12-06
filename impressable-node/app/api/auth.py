"""
Authentication API Endpoints.

Provides user registration, login, token refresh, and logout.
"""

import logging
import os
from typing import Literal, Optional

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field

from app.api.dependencies import get_current_user as _get_current_user_dep
from app.core.database import get_db
from app.services import accounts, local_auth_service
from app.core.auth_policy import auth_strict_enabled, env_bool
from app.core.limiter import limiter

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


# =============================================================================
# Request/Response Models
# =============================================================================


class RegisterRequest(BaseModel):
    """User registration request."""

    email: EmailStr
    password: str = Field(..., min_length=8, description="Password (min 8 characters)")
    username: Optional[str] = Field(None, min_length=3, max_length=50)
    given_name: Optional[str] = Field(None, max_length=100)
    family_name: Optional[str] = Field(None, max_length=100)
    # Needed in strict mode (beta and production): a code an operator issued, and the versions of the
    # Terms of Use and the Privacy Notice the person read (GET /api/auth/legal). The training choice
    # is optional and off unless it is turned on.
    invite_code: Optional[str] = Field(None, max_length=40)
    accepted_terms_version: Optional[str] = Field(None, max_length=64)
    accepted_privacy_version: Optional[str] = Field(None, max_length=64)
    training_opt_in: bool = False


class TokenBody(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class EmailBody(BaseModel):
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=128)


class DeleteAccountRequest(BaseModel):
    """An account with a password confirms with it. One made through Google or Apple has none and
    types ``DELETE`` instead (M5b)."""

    password: Optional[str] = Field(None, max_length=128)
    confirm: Optional[str] = Field(None, max_length=20)


class LoginRequest(BaseModel):
    """User login request."""

    email: EmailStr
    password: str
    device_id: Optional[str] = None
    client_type: Literal["android", "ios", "web"] = "android"


class RefreshRequest(BaseModel):
    """Token refresh request."""

    refresh_token: Optional[str] = None
    client_type: Literal["android", "ios", "web"] = "android"


class LogoutRequest(BaseModel):
    """Logout request."""

    refresh_token: Optional[str] = None


class ProviderSignUpFields(BaseModel):
    """What a new account needs, sent again after a 409 ``signup_required`` (M5b)."""

    invite_code: Optional[str] = Field(None, max_length=40)
    accepted_terms_version: Optional[str] = Field(None, max_length=64)
    accepted_privacy_version: Optional[str] = Field(None, max_length=64)
    training_opt_in: Optional[bool] = None
    given_name: Optional[str] = Field(None, max_length=100)
    family_name: Optional[str] = Field(None, max_length=100)

    def signup(self):
        from app.services.provider_signin import SignUp

        return SignUp(invite_code=self.invite_code, accepted_terms_version=self.accepted_terms_version,
                      accepted_privacy_version=self.accepted_privacy_version, training_opt_in=self.training_opt_in,
                      given_name=self.given_name, family_name=self.family_name)


class ProviderSignInRequest(ProviderSignUpFields):
    """Sign in with a Google or Apple identity token."""

    authorization_code: Optional[str] = Field(None, min_length=1, max_length=8192)
    id_token: str = Field(..., min_length=1, max_length=8192)
    nonce: Optional[str] = Field(None, max_length=512)
    device_id: Optional[str] = Field(None, max_length=100)
    client_type: Literal["android", "ios", "web"] = "android"


class ProviderHandoffRequest(BaseModel):
    """The hand-off page's verified token and the app's challenge, base64url(sha256(verifier))."""

    authorization_code: Optional[str] = Field(None, min_length=1, max_length=8192)
    id_token: str = Field(..., min_length=1, max_length=8192)
    nonce: Optional[str] = Field(None, max_length=512)
    challenge: str = Field(..., pattern=r"^[A-Za-z0-9_-]{43}$")


class ProviderRedeemRequest(ProviderSignUpFields):
    """The app's one-time code from the hand-off, with the verifier behind its challenge."""

    code: str = Field(..., min_length=1, max_length=200)
    verifier: str = Field(..., min_length=43, max_length=128)
    device_id: Optional[str] = Field(None, max_length=100)
    client_type: Literal["android", "ios", "web"] = "android"


class AuthResponse(BaseModel):
    """Authentication response with tokens."""

    access_token: str
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    expires_in: int
    user: dict


class RegisterResponse(BaseModel):
    """Sign-up answer. In strict mode there are no tokens yet: the email link comes first."""

    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    expires_in: Optional[int] = None
    user: Optional[dict] = None
    verification_required: bool = False
    message: Optional[str] = None


class TokenResponse(BaseModel):
    """Token refresh response."""

    access_token: str
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    expires_in: int


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str


# =============================================================================
# Authentication Endpoints
# =============================================================================


@router.post(
    "/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED
)
@limiter.limit("5/hour")
def register(request: Request, payload: RegisterRequest):
    """
    Register a new user account.

    Creates a new user with email/password and returns access + refresh tokens.

    **Password Requirements:**
    - Minimum 8 characters
    - At least one uppercase letter
    - At least one lowercase letter
    - At least one number

    **Example:**
    ```json
    {
        "email": "user@example.com",
        "password": "SecurePass123",
        "username": "john_doe",
        "given_name": "John",
        "family_name": "Doe"
    }
    ```

    **Returns:**
    - `access_token`: JWT access token (30 min expiration)
    - `refresh_token`: Refresh token (7 day expiration)
    - `user`: User profile information
    """
    if not env_bool("AUTH_REGISTRATION_ENABLED", True):
        raise HTTPException(status_code=404, detail="Not found")
    if auth_strict_enabled():
        # Beta and production: an invite code, then the emailed link, then sign-in.
        accounts.register_with_invite(
            email=payload.email, password=payload.password, code=payload.invite_code,
            username=payload.username, given_name=payload.given_name, family_name=payload.family_name,
            accepted_terms_version=payload.accepted_terms_version,
            accepted_privacy_version=payload.accepted_privacy_version,
            training_opt_in=payload.training_opt_in,
        )
        return {"verification_required": True,
                "message": "Account created. Follow the link we emailed you, then sign in."}
    try:
        # Create user
        user = local_auth_service.create_user(
            email=payload.email,
            password=payload.password,
            username=payload.username,
            given_name=payload.given_name,
            family_name=payload.family_name,
        )

        # Perform login to get tokens
        auth_result = local_auth_service.login(
            email=payload.email, password=payload.password
        )

        return auth_result

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Registration failed: {str(e)}",
        )


@router.post("/login", response_model=AuthResponse)
@limiter.limit("10/minute")
async def login(request: Request, response: Response, payload: LoginRequest):
    """
    Login with email and password.

    Authenticates user credentials and returns access + refresh tokens.

    **Example:**
    ```json
    {
        "email": "user@example.com",
        "password": "SecurePass123",
        "device_id": "mobile-app-v1"
    }
    ```

    **Returns:**
    - `access_token`: JWT access token (30 min expiration)
    - `refresh_token`: Refresh token (7 day expiration)
    - `user`: User profile information

    **Errors:**
    - `401 Unauthorized`: Invalid email or password
    - `403 Forbidden`: Account is disabled
    """
    try:
        auth_result = local_auth_service.login(
            email=payload.email,
            password=payload.password,
            device_id=payload.device_id,
        )
        if payload.client_type == "web":
            _set_refresh_cookie(response, auth_result["refresh_token"])
            auth_result["refresh_token"] = None
        response.headers["Cache-Control"] = "no-store"
        return auth_result

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Login failed: {str(e)}",
        )


# =============================================================================
# Sign in with Google and Apple (M5b, mobile/wire_contract_v1.md, "Routes the Android app calls")
# =============================================================================


def _log_refusal(provider: str, step: str, error: HTTPException) -> None:
    """A refused provider sign-in, as a warning: the provider, the step, the status and the reason code (15 Nov).
    Never the token, the invite code or the email."""
    detail = error.detail
    reason = detail.get("code") if isinstance(detail, dict) else detail
    logging.getLogger(__name__).warning("Provider sign-in refused (%s, %s): %s %s", provider, step,
                                        error.status_code, str(reason)[:80])


def _provider_answer(response: Response, auth_result: dict, client_type: str) -> dict:
    """As password sign-in answers: the web gets the refresh token as a cookie, not in the body."""
    if client_type == "web":
        _set_refresh_cookie(response, auth_result["refresh_token"])
        auth_result["refresh_token"] = None
    response.headers["Cache-Control"] = "no-store"
    return auth_result


# Declared before /provider/{provider} so that "redeem" is not read as a provider.
@router.post("/provider/redeem", response_model=AuthResponse)
@limiter.limit("10/minute")
def provider_redeem(request: Request, response: Response, payload: ProviderRedeemRequest):
    """Redeem a hand-off code with its verifier. 409 ``signup_required`` does not use the code up."""
    from app.services import provider_signin

    response.headers["Cache-Control"] = "no-store"
    try:
        result = provider_signin.redeem(payload.code, payload.verifier, payload.device_id, payload.signup())
    except HTTPException as error:
        _log_refusal("hand-off", "redeem", error)
        raise
    return _provider_answer(response, result, payload.client_type)


@router.post("/provider/{provider}", response_model=AuthResponse)
@limiter.limit("10/minute")
def provider_sign_in(request: Request, response: Response, provider: str, payload: ProviderSignInRequest):
    """Sign in with a Google or Apple ID token: a linked identity, else an account with the same
    verified email, else a new account (invite code and terms, or 409 ``signup_required``)."""
    from app.services import provider_signin

    response.headers["Cache-Control"] = "no-store"
    try:
        claims = provider_signin.verify_id_token(provider, payload.id_token, payload.nonce)
        result = provider_signin.sign_in(claims, payload.device_id, payload.signup(), payload.authorization_code)
    except HTTPException as error:
        _log_refusal(provider, "sign-in", error)
        raise
    return _provider_answer(response, result, payload.client_type)


@router.post("/provider/{provider}/handoff")
@limiter.limit("10/minute")
def provider_handoff(request: Request, response: Response, provider: str, payload: ProviderHandoffRequest):
    """The hand-off page: verify the token and keep its claims with the challenge for five minutes."""
    from app.services import provider_signin

    response.headers["Cache-Control"] = "no-store"
    try:
        claims = provider_signin.verify_id_token(provider, payload.id_token, payload.nonce)
        return {"code": provider_signin.start_handoff(claims, payload.challenge, payload.authorization_code)}
    except HTTPException as error:
        _log_refusal(provider, "hand-off", error)
        raise


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("60/minute")
async def refresh_token(
    request: Request,
    response: Response,
    payload: RefreshRequest,
    cg_refresh: Optional[str] = Cookie(None),
):
    """
    Refresh an access token.

    Uses a refresh token to obtain a new access token without re-authenticating.

    **Example:**
    ```json
    {
        "refresh_token": "your-refresh-token-here"
    }
    ```

    **Returns:**
    - `access_token`: New JWT access token (30 min expiration)

    **Errors:**
    - `401 Unauthorized`: Invalid or expired refresh token
    """
    try:
        raw_refresh = payload.refresh_token or cg_refresh
        if not raw_refresh:
            raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
        token_result = local_auth_service.refresh_access_token(raw_refresh)
        if payload.client_type == "web" or cg_refresh:
            _set_refresh_cookie(response, token_result["refresh_token"])
            token_result["refresh_token"] = None
        response.headers["Cache-Control"] = "no-store"
        return token_result

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Token refresh failed: {str(e)}",
        )


@router.post("/logout", response_model=MessageResponse)
@limiter.limit("30/minute")
async def logout(
    request: Request,
    response: Response,
    payload: LogoutRequest,
    cg_refresh: Optional[str] = Cookie(None),
):
    """
    Logout and revoke refresh token.

    Revokes the provided refresh token, effectively logging out the user from this device.

    **Example:**
    ```json
    {
        "refresh_token": "your-refresh-token-here"
    }
    ```

    **Returns:**
    - `message`: Confirmation message

    **Note:** To logout from all devices, use `/auth/logout-all` instead.
    """
    try:
        raw_refresh = payload.refresh_token or cg_refresh
        success = local_auth_service.logout(raw_refresh) if raw_refresh else False
        response.delete_cookie("cg_refresh", path="/api/auth")
        response.headers["Cache-Control"] = "no-store"

        if success:
            return {"message": "Successfully logged out"}
        else:
            return {"message": "Refresh token not found (may already be revoked)"}

    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Logout failed: {str(e)}",
        )


@router.post("/logout-all", response_model=MessageResponse)
@limiter.limit("10/minute")
async def logout_all(
    request: Request,
    response: Response,
    current_user: dict = Depends(_get_current_user_dep),
):
    user = local_auth_service.get_user_by_sub(current_user["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail="Invalid token")
    local_auth_service.end_all_sessions(user.id)
    response.delete_cookie("cg_refresh", path="/api/auth")
    response.headers["Cache-Control"] = "no-store"
    return {"message": "Successfully logged out from all devices"}


# =============================================================================
# The Terms of Use and the Privacy Notice (alpha plan M1.6)
# =============================================================================


@router.get("/legal")
def legal_documents(response: Response):
    """The documents in force and their versions. ``ready`` is false while either is unfinished."""
    from app.services import consent

    response.headers["Cache-Control"] = "no-store"
    return {"ready": consent.ready(),
            "documents": [{key: item[key] for key in ("name", "title", "version", "status")}
                          for item in consent.documents().values()]}


@router.get("/legal/{name}")
def legal_document(name: str, response: Response):
    from app.services import consent

    document = consent.documents().get(name)
    if document is None:
        raise HTTPException(status_code=404, detail="Not found")
    response.headers["Cache-Control"] = "no-store"
    return document


# =============================================================================
# Emailed links and account deletion (alpha plan M1.5)
# =============================================================================


@router.post("/verify-email", response_model=MessageResponse)
@limiter.limit("20/hour")
def verify_email(request: Request, payload: TokenBody):
    """Confirm an account from the link in its sign-up email. A link works once."""
    local_auth_service.verify_email(payload.token)
    return {"message": "Email confirmed. You can sign in now."}


@router.post("/resend-verification", response_model=MessageResponse)
@limiter.limit("5/hour")
def resend_verification(request: Request, payload: EmailBody):
    """Send the sign-up link again. The answer is the same whether or not the address has an account."""
    local_auth_service.resend_verification_email(payload.email)
    return {"message": "If that address has an account waiting to be confirmed, a new link is on its way."}


@router.post("/password-reset/request", response_model=MessageResponse)
@limiter.limit("5/hour")
def request_password_reset(request: Request, payload: EmailBody):
    """Email a password reset link. The answer is the same whether or not the address has an account."""
    accounts.request_password_reset(payload.email)
    return {"message": "If that address has an account, a reset link is on its way."}


@router.post("/password-reset/confirm", response_model=MessageResponse)
@limiter.limit("20/hour")
def confirm_password_reset(request: Request, payload: PasswordResetConfirm):
    """Set a new password from an emailed link. It works once and signs the account out everywhere."""
    accounts.reset_password(payload.token, payload.password)
    return {"message": "Password changed. Sign in with the new one."}


@router.post("/delete-account", response_model=MessageResponse)
@limiter.limit("5/hour")
def delete_account(
    request: Request,
    response: Response,
    payload: DeleteAccountRequest,
    current_user: dict = Depends(_get_current_user_dep),
    db=Depends(get_db),
):
    """Delete the caller's own account: its photos, books, collection and sign-in. An account with a
    password confirms with it; one without (made through Google or Apple) sends ``confirm: "DELETE"``."""
    from app.services.capture_object_store import get_capture_object_store

    user = local_auth_service.get_user_by_sub(current_user["user_id"])
    if not user:
        raise HTTPException(status_code=401, detail={"code": "wrong_password", "message": "That password is not right."})
    if user.password_hash:
        if not local_auth_service.verify_password(payload.password or "", user.password_hash):
            raise HTTPException(status_code=401, detail={"code": "wrong_password", "message": "That password is not right."})
    elif payload.confirm != "DELETE":
        raise HTTPException(status_code=400, detail="Type DELETE to confirm.")
    result = accounts.delete_account(db, get_capture_object_store(), user.sub, reason="self")
    response.delete_cookie("cg_refresh", path="/api/auth")
    response.headers["Cache-Control"] = "no-store"
    message = "Your account and everything in it have been deleted."
    if result["manual_apple_revocation"]:
        message += " In your Apple Account settings, open Sign in with Apple and stop using GradeCast."
    return {"message": message}


def _set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key="cg_refresh",
        value=token,
        max_age=30 * 24 * 60 * 60,
        httponly=True,
        secure=auth_strict_enabled(),
        samesite="strict",
        path="/api/auth",
    )


@router.get("/me")
async def me(current_user: dict = Depends(_get_current_user_dep)):
    """
    Get current user information from access token.

    Works with both local JWT (AUTH_PROVIDER=local) and AWS Cognito
    (AUTH_PROVIDER=cognito) tokens.

    **Headers:**
    - `Authorization: Bearer <access_token>`

    **Returns:**
    - User profile information

    **Errors:**
    - `401 Unauthorized`: Missing or invalid access token
    """
    auth_provider = os.getenv("AUTH_PROVIDER", "local").lower()

    if auth_provider == "cognito":
        # Cognito: token claims are the canonical source of truth —
        # no local user table to join against.
        return {
            "sub": current_user.get("user_id"),
            "email": current_user.get("email"),
            "username": current_user.get("username"),
            "email_verified": current_user.get("email_verified", False),
            "given_name": current_user.get("given_name"),
            "family_name": current_user.get("family_name"),
        }

    # Local mode: enrich with full profile from the DB
    try:
        user = local_auth_service.get_user_by_sub(current_user["user_id"])
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found"
            )
        return {
            "sub": user.sub,
            "email": user.email,
            "username": user.username,
            "email_verified": user.email_verified,
            "given_name": user.given_name,
            "family_name": user.family_name,
            # False for an account made through Google or Apple (M5b): it deletes itself with
            # confirm "DELETE" and can set a password through the password reset.
            "has_password": bool(user.password_hash),
            "created_at": user.created_at.isoformat(),
            "last_login_at": (
                user.last_login_at.isoformat() if user.last_login_at else None
            ),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=f"Profile fetch failed: {str(e)}"
        )


# =============================================================================
# Health Check
# =============================================================================


@router.get("/status")
async def auth_status():
    """
    Check authentication service status.

    Returns provider, configuration, and health information.
    """
    auth_provider = os.getenv("AUTH_PROVIDER", "local").lower()

    from app.services import problem_reports, provider_signin

    base = {
        "auth_provider": auth_provider,
        "database_connected": True,
        # Where to write when sign-in fails (Robert, 12 Nov, end of M2); None when no address is set.
        "support_email": problem_reports.support_email(),
        # Sign in with Google and Apple (M5b): the client ids the apps start a sign-in with.
        "providers": provider_signin.status_block(),
    }

    if auth_provider == "cognito":
        base.update({
            "service": "cognito",
            "cognito_pool_configured": bool(os.getenv("COGNITO_USER_POOL_ID")),
            "cognito_client_configured": bool(os.getenv("COGNITO_CLIENT_ID")),
            "region": os.getenv("AWS_REGION", "us-east-1"),
        })
    else:
        base.update({
            "service": "local-jwt",
            "jwt_configured": bool(os.getenv("JWT_SECRET_KEY")),
            "algorithm": os.getenv("JWT_ALGORITHM", "HS256"),
            "access_token_ttl_minutes": int(
                os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "30")
            ),
            "refresh_token_ttl_days": int(os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "7")),
        })

    return base

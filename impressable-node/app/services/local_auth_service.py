"""
Local Authentication Service - Self-hosted JWT authentication.

Handles user registration, login, JWT token generation, and refresh tokens.
Compatible with AWS Cognito patterns but runs locally.
"""

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional
from uuid import uuid4

import bcrypt
from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.core.auth_policy import auth_strict_enabled
from app.core.database import get_db_session
from app.models.db_models import RefreshToken, User, VerificationToken

# =============================================================================
# Configuration
# =============================================================================

def _jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET_KEY", "")
    if not secret:
        raise ValueError("JWT_SECRET_KEY not configured")
    return secret


def _access_minutes() -> int:
    return int(os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", "15"))


def _refresh_days() -> int:
    return int(os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", "30"))


def _issuer() -> str:
    return os.getenv("JWT_ISSUER", "comic-grader")


def _audience() -> str:
    return os.getenv("JWT_AUDIENCE", "comic-grader-beta")


def as_utc(value: datetime) -> datetime:
    """A stored time as an aware UTC time (SQLite hands them back without a zone)."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# =============================================================================
# Password Hashing
# =============================================================================


def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against a bcrypt hash."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"), hashed_password.encode("utf-8")
        )
    except Exception:
        return False


# =============================================================================
# JWT Token Management
# =============================================================================


def create_access_token(
    user_id: str,
    email: str,
    token_version: int = 0,
    expires_delta: Optional[timedelta] = None,
) -> str:
    """
    Create a JWT access token.

    Args:
        user_id: User's sub (unique identifier)
        email: User's email
        expires_delta: Custom expiration time (default: 30 minutes)

    Returns:
        JWT token string
    """
    if expires_delta is None:
        expires_delta = timedelta(minutes=_access_minutes())

    now = datetime.now(timezone.utc)
    expire = now + expires_delta

    payload = {
        "sub": user_id,
        "email": email,
        "iss": _issuer(),
        "aud": _audience(),
        "exp": expire,
        "iat": now,
        "nbf": now,
        "jti": str(uuid4()),
        "type": "access",
        "token_version": token_version,
    }

    encoded_jwt = jwt.encode(
        payload,
        _jwt_secret(),
        algorithm="HS256",
        headers={"kid": os.getenv("JWT_KEY_ID", "current")},
    )
    return encoded_jwt


def create_refresh_token() -> str:
    """Generate a secure random refresh token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Hash a token using SHA256 for storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_access_token(token: str) -> Dict:
    """
    Verify and decode a JWT access token.

    Args:
        token: JWT token string

    Returns:
        Decoded token payload

    Raises:
        HTTPException: If token is invalid or expired
    """
    if not os.getenv("JWT_SECRET_KEY"):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT_SECRET_KEY not configured",
        )

    try:
        header = jwt.get_unverified_header(token)
        key_id = header.get("kid")
        current_key_id = os.getenv("JWT_KEY_ID", "current")
        previous_key_id = os.getenv("JWT_PREVIOUS_KEY_ID", "previous")
        if key_id == current_key_id:
            secret = _jwt_secret()
        elif key_id == previous_key_id and os.getenv("JWT_PREVIOUS_SECRET_KEY"):
            secret = os.environ["JWT_PREVIOUS_SECRET_KEY"]
        else:
            raise JWTError("unknown signing key")
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            issuer=_issuer(),
            audience=_audience(),
            options={"require_exp": True, "require_iat": True, "require_nbf": True},
        )

        # Verify token type
        if payload.get("type") != "access":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token type"
            )

        if not payload.get("jti") or "token_version" not in payload:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token claims",
            )

        from app.core.auth_policy import auth_strict_enabled

        if auth_strict_enabled():
            user = get_user_by_sub(str(payload.get("sub") or ""))
            if (
                not user
                or not user.enabled
                or user.account_status != "CONFIRMED"
                or int(payload.get("token_version", -1)) != int(user.token_version or 0)
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid token",
                )
        return payload

    except JWTError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# =============================================================================
# User Management
# =============================================================================


def create_user(
    email: str,
    password: str,
    username: Optional[str] = None,
    given_name: Optional[str] = None,
    family_name: Optional[str] = None,
) -> User:
    """
    Create a new user account.

    Args:
        email: User email (unique)
        password: Plain text password (will be hashed)
        username: Optional username
        given_name: Optional first name
        family_name: Optional last name

    Returns:
        Created User object

    Raises:
        HTTPException: If email already exists
    """
    with get_db_session() as db:
        user = new_user(db, email, password, username, given_name, family_name)
        db.commit()
        db.refresh(user)

        # Send verification email
        try:
            _send_verification_email(db, user)
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(f"Failed to send verification email: {e}")

        db.expunge(user)
        return user


def new_user(
    db: Session,
    email: str,
    password: str,
    username: Optional[str] = None,
    given_name: Optional[str] = None,
    family_name: Optional[str] = None,
) -> User:
    """Add an unconfirmed account to ``db`` and flush it. The caller commits.

    Raises 400 when the email or the username is taken.
    """
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )
    if username and db.query(User).filter(User.username == username).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already taken",
        )
    user = User(
        sub=str(uuid4()),
        email=email,
        username=username,
        given_name=given_name,
        family_name=family_name,
        password_hash=hash_password(password),
        email_verified=False,
        account_status="UNCONFIRMED",
    )
    db.add(user)
    db.flush()
    return user


def authenticate_user(email: str, password: str) -> User:
    """
    Authenticate a user with email and password.

    Args:
        email: User email
        password: Plain text password

    Returns:
        User object if authentication successful

    Raises:
        HTTPException: If credentials are invalid
    """
    with get_db_session() as db:
        user = db.query(User).filter(User.email == email).first()

        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        if not user.enabled or (
            auth_strict_enabled() and user.account_status != "CONFIRMED"
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        if not verify_password(password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        # Update last login
        user.last_login_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(user)

        # Expunge the user from the session
        db.expunge(user)

        return user


def get_user_by_sub(sub: str) -> Optional[User]:
    """Get user by sub (unique identifier)."""
    with get_db_session() as db:
        user = db.query(User).filter(User.sub == sub).first()
        if user:
            db.expunge(user)
        return user


def get_user_by_email(email: str) -> Optional[User]:
    """Get user by email."""
    with get_db_session() as db:
        user = db.query(User).filter(User.email == email).first()
        if user:
            db.expunge(user)
        return user


# =============================================================================
# Refresh Token Management
# =============================================================================


def store_refresh_token(
    user_id: str,
    token: str,
    device_id: Optional[str] = None,
    user_agent: Optional[str] = None,
    ip_address: Optional[str] = None,
    family_id: Optional[str] = None,
    parent_token_id: Optional[str] = None,
) -> RefreshToken:
    """
    Store a refresh token in the database.

    Args:
        user_id: User's UUID
        token: Refresh token string
        device_id: Optional device identifier
        user_agent: Optional user agent string
        ip_address: Optional IP address

    Returns:
        RefreshToken object
    """
    with get_db_session() as db:
        expires_at = datetime.now(timezone.utc) + timedelta(
            days=_refresh_days()
        )

        refresh_token = RefreshToken(
            user_id=user_id,
            token_hash=hash_token(token),
            family_id=family_id or str(uuid4()),
            parent_token_id=parent_token_id,
            device_id=device_id,
            user_agent=user_agent,
            ip_address=ip_address,
            expires_at=expires_at,
        )

        db.add(refresh_token)
        db.commit()
        db.refresh(refresh_token)

        # Expunge from session
        db.expunge(refresh_token)

        return refresh_token


def verify_refresh_token(token: str) -> Optional[RefreshToken]:
    """
    Verify a refresh token and return the stored token object.

    Args:
        token: Refresh token string

    Returns:
        RefreshToken object if valid, None otherwise
    """
    with get_db_session() as db:
        token_hash_value = hash_token(token)

        refresh_token = (
            db.query(RefreshToken)
            .filter(RefreshToken.token_hash == token_hash_value)
            .first()
        )

        if not refresh_token:
            return None

        # Check if token is expired
        if as_utc(refresh_token.expires_at) < datetime.now(timezone.utc):
            return None

        # Check if token is revoked
        if refresh_token.revoked_at is not None:
            return None

        # Expunge from session
        db.expunge(refresh_token)

        return refresh_token


def revoke_refresh_token(token: str) -> bool:
    """
    Revoke a refresh token (logout).

    Args:
        token: Refresh token string

    Returns:
        True if revoked, False if not found
    """
    with get_db_session() as db:
        token_hash_value = hash_token(token)

        refresh_token = (
            db.query(RefreshToken)
            .filter(RefreshToken.token_hash == token_hash_value)
            .first()
        )

        if not refresh_token:
            return False

        refresh_token.revoked_at = datetime.now(timezone.utc)
        refresh_token.revoked_reason = "logout"
        db.commit()

        return True


def revoke_all_user_tokens(user_id: str) -> int:
    """
    Revoke all refresh tokens for a user (logout from all devices).

    Args:
        user_id: User's UUID

    Returns:
        Number of tokens revoked
    """
    with get_db_session() as db:
        tokens = (
            db.query(RefreshToken)
            .filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .all()
        )

        count = 0
        for token in tokens:
            token.revoked_at = datetime.now(timezone.utc)
            token.revoked_reason = "logout_all"
            count += 1

        db.commit()

        return count


def end_all_sessions(user_id: str) -> int:
    """Sign an account out everywhere, now: revoke its refresh tokens and raise its token version,
    so access tokens already issued stop being accepted (strict mode checks the version).

    Args:
        user_id: User's UUID (``users.id``)

    Returns:
        Number of refresh tokens revoked
    """
    revoked = revoke_all_user_tokens(user_id)
    with get_db_session() as db:
        user = db.query(User).filter(User.id == user_id).first()
        if user:
            user.token_version = int(user.token_version or 0) + 1
            db.commit()
    return revoked


# =============================================================================
# Complete Auth Flow
# =============================================================================


def login(email: str, password: str, device_id: Optional[str] = None) -> Dict:
    """
    Complete login flow: authenticate user and return tokens.

    Args:
        email: User email
        password: Plain text password
        device_id: Optional device identifier

    Returns:
        Dict with access_token, refresh_token, and user info
    """
    return issue_tokens(authenticate_user(email, password), device_id)


def issue_tokens(user: User, device_id: Optional[str] = None) -> Dict:
    """The sign-in answer for an account already proven: an access token, a stored refresh token and
    the profile. Shared by password sign-in and provider sign-in (M5b)."""
    access_token = create_access_token(user.sub, user.email, int(user.token_version or 0))

    # Generate and store refresh token
    refresh_token_str = create_refresh_token()
    store_refresh_token(user_id=user.id, token=refresh_token_str, device_id=device_id)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token_str,
        "token_type": "bearer",
        "expires_in": _access_minutes() * 60,
        "user": {
            "sub": user.sub,
            "email": user.email,
            "username": user.username,
            "email_verified": user.email_verified,
        },
    }


def refresh_access_token(refresh_token: str) -> Dict:
    """
    Refresh an access token using a refresh token.

    Args:
        refresh_token: Refresh token string

    Returns:
        Dict with new access_token

    Raises:
        HTTPException: If refresh token is invalid
    """
    with get_db_session() as db:
        token_obj = db.query(RefreshToken).filter(
            RefreshToken.token_hash == hash_token(refresh_token)
        ).first()
        if not token_obj:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired refresh token",
            )
        user = db.query(User).filter(User.id == token_obj.user_id).first()
        now = datetime.now(timezone.utc)
        expires_at = token_obj.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if token_obj.revoked_at is not None:
            db.query(RefreshToken).filter(
                RefreshToken.family_id == token_obj.family_id,
                RefreshToken.revoked_at.is_(None),
            ).update(
                {
                    RefreshToken.revoked_at: now,
                    RefreshToken.revoked_reason: "reuse_detected",
                },
                synchronize_session=False,
            )
            if user:
                user.token_version = int(user.token_version or 0) + 1
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired refresh token",
            )
        if (
            expires_at < now
            or not user
            or not user.enabled
            or (auth_strict_enabled() and user.account_status != "CONFIRMED")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired refresh token",
            )

        rotated_raw = create_refresh_token()
        rotated = RefreshToken(
            user_id=user.id,
            token_hash=hash_token(rotated_raw),
            family_id=token_obj.family_id,
            parent_token_id=str(token_obj.id),
            device_id=token_obj.device_id,
            user_agent=token_obj.user_agent,
            ip_address=token_obj.ip_address,
            expires_at=now + timedelta(days=_refresh_days()),
        )
        db.add(rotated)
        db.flush()
        token_obj.used_at = now
        token_obj.revoked_at = now
        token_obj.revoked_reason = "rotated"
        token_obj.replaced_by_token_id = str(rotated.id)
        access_token = create_access_token(
            user.sub,
            user.email,
            int(user.token_version or 0),
        )
        db.commit()
        return {
            "access_token": access_token,
            "refresh_token": rotated_raw,
            "token_type": "bearer",
            "expires_in": _access_minutes() * 60,
        }


def logout(refresh_token: str) -> bool:
    """
    Logout by revoking refresh token.

    Args:
        refresh_token: Refresh token to revoke

    Returns:
        True if successful
    """
    return revoke_refresh_token(refresh_token)


# =============================================================================
# Email Verification
# =============================================================================

VERIFICATION_TOKEN_EXPIRE_HOURS = int(os.getenv("VERIFICATION_TOKEN_EXPIRE_HOURS", "24"))


def _send_verification_email(db: Session, user: "User") -> None:
    """Generate a verification token and send the verification email."""
    raw_token = secrets.token_urlsafe(32)
    token_hash_value = hash_token(raw_token)

    expires_at = datetime.now(timezone.utc) + timedelta(hours=VERIFICATION_TOKEN_EXPIRE_HOURS)

    vt = VerificationToken(
        user_id=user.id,
        token_hash=token_hash_value,
        token_type="email_verify",
        expires_at=expires_at,
    )
    db.add(vt)
    db.commit()

    try:
        from app.services.email_service import send_email
        import asyncio

        base_url = (os.getenv("APP_BASE_URL") or "http://localhost:5031").rstrip("/")
        verify_url = f"{base_url}/auth/verify-email?token={raw_token}"

        html = f"""
        <h2>Welcome to GradeCast!</h2>
        <p>Verify your email by clicking: <a href="{verify_url}">Verify Email</a></p>
        <p>This link expires in {VERIFICATION_TOKEN_EXPIRE_HOURS} hours.</p>
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(send_email(user.email, "Verify your email - GradeCast", html))
        except RuntimeError:
            asyncio.run(send_email(user.email, "Verify your email - GradeCast", html))
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Email service unavailable: {e}")


def verify_email(token: str) -> bool:
    """Verify a user's email using the verification token."""
    token_hash_value = hash_token(token)

    with get_db_session() as db:
        vt = (
            db.query(VerificationToken)
            .filter(
                VerificationToken.token_hash == token_hash_value,
                VerificationToken.token_type == "email_verify",
            )
            .first()
        )

        if not vt:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid verification token")
        if vt.used_at is not None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Token already used")
        if as_utc(vt.expires_at) < datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Verification token expired")

        vt.used_at = datetime.now(timezone.utc)
        user = db.query(User).filter(User.id == vt.user_id).first()
        if user:
            user.email_verified = True
            user.account_status = "CONFIRMED"
        db.commit()
        return True


def resend_verification_email(email: str) -> bool:
    """Resend verification email for unverified accounts. Always returns True for security."""
    with get_db_session() as db:
        user = db.query(User).filter(User.email == email).first()
        if user and not user.email_verified:
            _send_verification_email(db, user)
    return True

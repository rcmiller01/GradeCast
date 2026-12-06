import os
from functools import lru_cache
from typing import Optional

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import Settings
from app.core.user_config import SessionLocal, UserConfigStore


@lru_cache()
def get_settings() -> Settings:
    return Settings()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_user_config_store(db: Session = Depends(get_db)) -> UserConfigStore:
    return UserConfigStore(db)


async def get_current_user(authorization: Optional[str] = Header(None)) -> dict:
    """
    FastAPI dependency: verify Bearer token and return user dict.

    Routes between providers based on the AUTH_PROVIDER env var:
      - ``local``   (default) — HS256 JWT signed with JWT_SECRET_KEY; used in dev
      - ``cognito``           — RS256 JWT from AWS Cognito; used in production

    Returns a dict with at minimum: user_id, email, username, email_verified.
    Raises HTTP 401 on missing / invalid / expired tokens.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization.split(" ", 1)[1]

    auth_provider = os.getenv("AUTH_PROVIDER", "local").lower()

    if auth_provider == "cognito":
        from app.services.cognito_service import get_cognito_service
        return get_cognito_service().get_user_from_token(token)

    # Default: local HS256 JWT
    from app.services import local_auth_service
    payload = local_auth_service.verify_access_token(token)
    return {
        "user_id": payload.get("sub"),
        "email": payload.get("email"),
        "username": payload.get("sub"),
        "email_verified": True,
    }

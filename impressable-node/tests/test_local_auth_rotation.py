from contextlib import contextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.db_models import RefreshToken, User
from app.services import local_auth_service


@pytest.fixture
def auth_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'auth.db'}")
    User.__table__.create(engine)
    RefreshToken.__table__.create(engine)
    factory = sessionmaker(bind=engine)

    @contextmanager
    def session_scope():
        session = factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    monkeypatch.setattr(local_auth_service, "get_db_session", session_scope)
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-with-at-least-32-bytes")
    monkeypatch.setenv("JWT_KEY_ID", "beta-1")
    monkeypatch.setenv("JWT_ISSUER", "test-issuer")
    monkeypatch.setenv("JWT_AUDIENCE", "test-audience")

    with session_scope() as db:
        db.add(
            User(
                id="aaaaaaaa-0000-0000-0000-000000000001",
                sub="user-sub-1",
                email="primary@example.test",
                username="primary",
                password_hash=local_auth_service.hash_password("ValidPassword1!"),
                email_verified=True,
                enabled=True,
                account_status="CONFIRMED",
                token_version=0,
            )
        )
    return factory


def test_access_token_has_locked_claims_and_key_id(auth_db):
    result = local_auth_service.login(
        "primary@example.test",
        "ValidPassword1!",
        device_id="android-install",
    )
    header = local_auth_service.jwt.get_unverified_header(result["access_token"])
    payload = local_auth_service.jwt.decode(
        result["access_token"],
        "test-secret-with-at-least-32-bytes",
        algorithms=["HS256"],
        issuer="test-issuer",
        audience="test-audience",
    )
    assert header["kid"] == "beta-1"
    assert payload["type"] == "access"
    assert payload["token_version"] == 0
    assert payload["jti"]
    assert payload["nbf"]


def test_refresh_rotates_and_reuse_revokes_family(auth_db):
    login = local_auth_service.login(
        "primary@example.test",
        "ValidPassword1!",
        device_id="android-install",
    )
    rotated = local_auth_service.refresh_access_token(login["refresh_token"])
    assert rotated["refresh_token"] != login["refresh_token"]

    with pytest.raises(HTTPException) as reused:
        local_auth_service.refresh_access_token(login["refresh_token"])
    assert reused.value.status_code == 401

    session = auth_db()
    try:
        tokens = session.query(RefreshToken).all()
        assert len(tokens) == 2
        assert all(token.revoked_at is not None for token in tokens)
        assert session.query(User).one().token_version == 1
    finally:
        session.close()

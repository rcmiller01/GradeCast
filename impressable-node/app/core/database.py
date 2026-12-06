"""PostgreSQL database connection and session management."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import Session, sessionmaker, with_loader_criteria
from sqlalchemy.pool import QueuePool

# Base class for ORM models
Base = declarative_base()


def get_database_url() -> str:
    """Get database URL from environment or fall back to a local default with no password
    (Postgres then takes it from PGPASSWORD or ~/.pgpass)."""
    return os.getenv(
        "DATABASE_URL", "postgresql://dev@localhost:5432/comic_grader"
    )


def create_db_engine(url: str | None = None) -> Engine:
    """Create SQLAlchemy engine with connection pooling."""
    if url is None:
        url = get_database_url()

    engine = create_engine(
        url,
        poolclass=QueuePool,
        pool_size=5,
        max_overflow=10,
        pool_pre_ping=True,  # Verify connections before using
        echo=False,  # Set to True for SQL query logging
    )

    # Set timezone to UTC for all connections
    @event.listens_for(engine, "connect")
    def set_timezone(dbapi_conn, connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("SET TIME ZONE 'UTC';")
        cursor.close()

    return engine


# Global engine and session factory
_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def init_db(url: str | None = None) -> None:
    """Initialize database engine and session factory."""
    global _engine, _SessionLocal

    _engine = create_db_engine(url)
    _SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=_engine)


def get_engine() -> Engine:
    """Get the global database engine."""
    if _engine is None:
        init_db()
    return _engine


def get_session_factory() -> sessionmaker:
    """Get the global session factory."""
    if _SessionLocal is None:
        init_db()
    return _SessionLocal


@event.listens_for(Session, "do_orm_execute")
def _hide_deleted_collections(state) -> None:
    """Single chokepoint for Recently deleted: ORM selects never see soft-deleted comics.

    Only app/services/recently_deleted.py opts out, with
    ``execution_options(include_deleted=True)``. Raw SQL does not pass through here;
    tests/test_recently_deleted.py guards against unfiltered raw reads of collections.
    """
    if not state.is_select or state.execution_options.get("include_deleted", False):
        return
    from app.models.db_models import Collection  # deferred: db_models imports Base from here

    state.statement = state.statement.options(
        with_loader_criteria(Collection, Collection.deleted_at.is_(None), include_aliases=True)
    )


@contextmanager
def get_db_session() -> Generator[Session, None, None]:
    """
    Context manager for database sessions.

    Usage:
        with get_db_session() as db:
            result = db.query(User).filter(User.id == user_id).first()
    """
    SessionLocal = get_session_factory()
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_tables() -> None:
    """Create all tables defined in Base metadata."""
    engine = get_engine()
    Base.metadata.create_all(bind=engine)


def drop_tables() -> None:
    """Drop all tables (use with caution!)."""
    engine = get_engine()
    Base.metadata.drop_all(bind=engine)


# FastAPI dependency for getting DB session
def get_db() -> Generator[Session, None, None]:
    """
    FastAPI dependency for database sessions.

    Usage:
        @app.get("/users/{user_id}")
        def get_user(user_id: int, db: Session = Depends(get_db)):
            return db.query(User).filter(User.id == user_id).first()
    """
    SessionLocal = get_session_factory()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

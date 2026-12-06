"""One in-memory SQLite database with every table, for tests that need no Postgres server.

Collection.tags already has a JSON variant for SQLite (db_models.py). The pgvector column has no
SQLite type, so it compiles to BLOB here. Importing this module registers that once for every test.
"""

from sqlalchemy import create_engine, event
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import database
from app.models import db_models

try:  # pgvector is only needed to compile the cover_embedding column on SQLite
    from pgvector.sqlalchemy import Vector

    @compiles(Vector, "sqlite")
    def _vector_as_blob(_type, _compiler, **_kw):
        return "BLOB"
except ImportError:  # pragma: no cover
    pass


def sqlite_engine():
    """Every table, with foreign keys enforced as Postgres does. StaticPool: one shared in-memory
    database, so a TestClient's worker thread sees the same rows."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_conn, _record):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    db_models.Base.metadata.create_all(engine)
    return engine


def use_sqlite(monkeypatch, engine):
    """Point app.core.database at ``engine`` for one test (any engine: a test may pass a throwaway
    PostgreSQL); returns its session factory."""
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setattr(database, "_SessionLocal", factory)
    return factory

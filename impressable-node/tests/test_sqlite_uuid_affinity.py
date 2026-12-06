"""Regression: a uuid4 whose hex reads as a number must round-trip through the SQLite test database.

Seen in CI on 2026-10-10 (Backend Tests, test_human_link_truth): sqlalchemy.dialects.postgresql.UUID
renders the type name UUID on SQLite, which gives the column NUMERIC affinity. SQLAlchemy binds the id
as 32 hex characters, and a uuid4 whose hex is all digits plus one 'e' (about 1.5 per million, for
example 5e8172...) is a well-formed real literal, so SQLite stores it as the REAL inf and reading the
row back fails in the UUID result processor with "'float' object has no attribute 'replace'".
PostgreSQL has a native UUID type and is not affected.
"""
from uuid import RFC_4122, UUID

import pytest
from sqlalchemy import Column, MetaData, Table, create_engine, select, text
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Session

from app.models.db_models import AuditSession

NUMERIC_LOOKING = "5e817234-9012-4448-8234-567890123456"  # hex 5e8172... reads as the real literal 5e8172...


def test_numeric_looking_fixture_is_valid_uuid4():
    parsed = UUID(NUMERIC_LOOKING)
    assert parsed.variant == RFC_4122
    assert parsed.version == 4


def test_legacy_uuid_column_coerces_fixture_to_real_infinity():
    table = Table("legacy_ids", MetaData(), Column("id", PostgreSQLUUID(as_uuid=False), primary_key=True))
    with create_engine("sqlite://").begin() as conn:
        table.create(conn)
        conn.execute(table.insert().values(id=NUMERIC_LOOKING))
        assert conn.exec_driver_sql("select typeof(id), id from legacy_ids").one() == ("real", float("inf"))
        with pytest.raises(AttributeError, match="replace"):
            conn.execute(select(table.c.id)).scalar_one()


def test_numeric_looking_uuid_round_trips_on_sqlite():
    engine = create_engine("sqlite://")
    AuditSession.__table__.create(engine)
    with Session(engine) as db:
        db.add(AuditSession(id=NUMERIC_LOOKING, audit_session_id="capture:s:front_flat", user_id="u", view="front_flat"))
        db.commit()
        assert db.execute(text("select typeof(id) from audit_sessions")).scalar() == "text"
        assert db.query(AuditSession).filter_by(audit_session_id="capture:s:front_flat").one().id == NUMERIC_LOOKING

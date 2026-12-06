"""Synthetic human outlines: geometry validation and event projection."""
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from app.models.audit import AuditEventState, AuditProposalUpsert
from app.api.routes_audit import _apply_event_to_proposal

POLYGON = [[100, 100], [400, 200], [300, 400], [200, 250], [100, 400]]


def test_outline_envelope_and_wire_roundtrip():
    proposal = AuditProposalUpsert(id="synthetic", family="crease_bend", bbox=[0, 0, 1, 1], polygon=POLYGON, originalPolygon=POLYGON)
    assert proposal.bbox == [100, 100, 400, 400]
    assert proposal.original_bbox == proposal.bbox
    wire = proposal.model_dump(mode="json", by_alias=True)
    assert wire["polygon"] == wire["originalPolygon"] == POLYGON
    assert AuditProposalUpsert.model_validate(wire) == proposal
    assert AuditProposalUpsert(id="legacy", family="crease_bend", bbox=[0, 0, 30, 30]).polygon is None


@pytest.mark.parametrize("points", [
    [[0, 0], [100, 100], [0, 100], [100, 0]], [[0, 0], [0, 0], [100, 100]],
    [[0, 0], [1001, 100], [10, 100]], [[0, 0], [float('nan'), 100], [10, 100]],
    [[0, 0], [10, 10], [20, 20]], [[0], [1, 2], [3, 4]], [[1, 2]] * 129,
])
def test_invalid_outlines_fail_before_save(points):
    with pytest.raises(ValidationError):
        AuditEventState(polygon=points)


def test_event_preserves_missing_outline_and_explicitly_clears_reset():
    record = SimpleNamespace(bbox=None, polygon=None)
    def apply(**state):
        _apply_event_to_proposal(record, SimpleNamespace(after=AuditEventState(**state), created_at_client=None))
    apply(polygon=POLYGON)
    assert record.bbox == [100, 100, 400, 400]
    expected = record.polygon
    apply(family='crease_bend')
    assert record.polygon == expected
    apply(polygon=None, bbox=[0, 0, 30, 30])
    assert record.polygon is None and record.bbox == [0, 0, 30, 30]


def test_additive_migration_preserves_existing_boxes_and_reverses(tmp_path):
    import importlib.util
    from pathlib import Path
    from sqlalchemy import create_engine, inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path = Path(__file__).resolve().parents[1] / "migrations/versions/022_audit_outlines.py"
    spec = importlib.util.spec_from_file_location("outlines_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.sqlite'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE audit_proposals (id INTEGER PRIMARY KEY, bbox JSON)")
        conn.exec_driver_sql("INSERT INTO audit_proposals VALUES (1, '[10,20,30,40]')")
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        assert conn.exec_driver_sql("SELECT bbox, polygon, original_polygon FROM audit_proposals").one() == ('[10,20,30,40]', None, None)
        migration.downgrade()
        assert {c['name'] for c in inspect(conn).get_columns('audit_proposals')} == {'id', 'bbox'}


def test_serialized_events_keep_absence_distinct_from_explicit_outline_reset():
    assert "polygon" not in AuditEventState(family="crease_bend").model_dump(mode="json")
    assert AuditEventState(polygon=None).model_dump(mode="json")["polygon"] is None
    legacy = AuditProposalUpsert(id="legacy", family="crease_bend", bbox=[1, 2, 3, 4])
    assert "polygon" not in legacy.model_dump(mode="json", by_alias=True)
    assert "originalPolygon" not in legacy.model_dump(mode="json", by_alias=True)

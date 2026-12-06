"""Research-only immutable evidence and per-copy command sequencing."""

from datetime import datetime, timezone

from sqlalchemy import JSON, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, event

from app.core.database import Base


def now():
    return datetime.now(timezone.utc)


class HumanLinkCopy(Base):
    __tablename__ = "human_link_copies"
    id = Column(String(36), primary_key=True)
    user_id = Column(String(100), nullable=False, index=True)
    sequence = Column(Integer, nullable=False, default=0)
    head_sha256 = Column(String(64), nullable=False)
    enrollment_id = Column(String(64), nullable=True)
    enrollment_role = Column(String(30), nullable=True)


class HumanLinkBinding(Base):
    __tablename__ = "human_link_bindings"
    submission_id = Column(String(36), ForeignKey("capture_submissions.id", ondelete="RESTRICT"), primary_key=True)
    physical_copy_id = Column(String(36), ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False, index=True)
    user_id = Column(String(100), nullable=False)
    identity_snapshot_sha256 = Column(String(64), nullable=False)


class HumanLinkSnapshot(Base):
    __tablename__ = "human_link_snapshots"
    id = Column(String(64), primary_key=True)
    physical_copy_id = Column(String(36), ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False, index=True)
    user_id = Column(String(100), nullable=False)
    submission_id = Column(String(36), ForeignKey("capture_submissions.id", ondelete="RESTRICT"), nullable=False)
    payload = Column(JSON, nullable=False)


class HumanLinkReceipt(Base):
    __tablename__ = "human_link_receipts"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(100), nullable=False)
    asset_id = Column(String(36), ForeignKey("capture_assets.id", ondelete="RESTRICT"), nullable=False, index=True)
    source_sha256 = Column(String(64), nullable=False)
    document_sha256 = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)
    imported_at = Column(DateTime(timezone=True), nullable=False, default=now)


class HumanLinkEvent(Base):
    __tablename__ = "human_link_events"
    id = Column(String(36), primary_key=True)
    physical_copy_id = Column(String(36), ForeignKey("human_link_copies.id", ondelete="RESTRICT"), nullable=False)
    user_id = Column(String(100), nullable=False)
    client_event_id = Column(String(100), nullable=False)
    sequence = Column(Integer, nullable=False)
    event_type = Column(String(40), nullable=False)
    request_sha256 = Column(String(64), nullable=False)
    previous_sha256 = Column(String(64), nullable=False)
    event_sha256 = Column(String(64), nullable=False)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)
    __table_args__ = (
        UniqueConstraint("physical_copy_id", "sequence", name="uq_human_link_copy_sequence"),
        UniqueConstraint("user_id", "client_event_id", name="uq_human_link_owner_command"),
    )


class HumanLinkEnrollment(Base):
    __tablename__ = "human_link_enrollments"
    id = Column(String(64), primary_key=True)
    user_id = Column(String(100), nullable=False)
    client_event_id = Column(String(100), nullable=False)
    request_sha256 = Column(String(64), nullable=False)
    manifest = Column(JSON, nullable=False)
    private_members = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)
    __table_args__ = (UniqueConstraint("user_id", "client_event_id", name="uq_human_link_enrollment_command"),)


IMMUTABLE_MODELS = (HumanLinkBinding, HumanLinkSnapshot, HumanLinkReceipt, HumanLinkEvent, HumanLinkEnrollment)
TABLES = (HumanLinkCopy.__table__, *(model.__table__ for model in IMMUTABLE_MODELS))


def _reject_mutation(*args):
    raise ValueError("human-link evidence is append-only")


for model in IMMUTABLE_MODELS:
    event.listen(model, "before_update", _reject_mutation)
    event.listen(model, "before_delete", _reject_mutation)

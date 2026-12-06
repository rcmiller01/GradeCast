"""Add deterministic client ordering to audit events.

Revision ID: 010_audit_event_client_sequence
Revises: 009_audit_vlm_review_reasons
Create Date: 2026-07-17
"""

from alembic import op


revision = "010_audit_event_client_sequence"
down_revision = "009_audit_vlm_review_reasons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable keeps already-queued and historical event payloads compatible.
    op.execute("ALTER TABLE audit_events ADD COLUMN IF NOT EXISTS client_sequence INTEGER")
    op.execute(
        "ALTER TABLE audit_events DROP CONSTRAINT IF EXISTS valid_audit_event_client_sequence"
    )
    op.execute(
        "ALTER TABLE audit_events ADD CONSTRAINT valid_audit_event_client_sequence "
        "CHECK (client_sequence IS NULL OR client_sequence >= 0)"
    )


def downgrade() -> None:
    # Intentionally non-destructive: keep ordering metadata once recorded.
    pass

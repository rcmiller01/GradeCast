"""Add comic identity/slab metadata + edit ledger columns to audit_sessions.

Revision ID: 011_audit_session_comic_metadata
Revises: 010_audit_event_client_sequence
Create Date: 2026-07-17

WO-2026-07-17-A: surfaces the premium pipeline's identity/slab_metadata on the
audit session so PWA-side human metadata edits can round-trip through the
existing audit sync. Named `comic_metadata` (not `metadata`) because
SQLAlchemy's declarative Base reserves the `metadata` attribute name.
"""

from alembic import op


revision = "011_audit_session_comic_metadata"
down_revision = "010_audit_event_client_sequence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Nullable JSON columns keep every existing session row valid as-is.
    op.execute("ALTER TABLE audit_sessions ADD COLUMN IF NOT EXISTS comic_metadata JSON")
    op.execute("ALTER TABLE audit_sessions ADD COLUMN IF NOT EXISTS metadata_edits JSON")


def downgrade() -> None:
    op.execute("ALTER TABLE audit_sessions DROP COLUMN IF EXISTS metadata_edits")
    op.execute("ALTER TABLE audit_sessions DROP COLUMN IF EXISTS comic_metadata")

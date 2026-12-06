"""Add human severity bands to audit proposals.

Revision ID: 008_audit_proposal_severity_band
Revises: 007_widen_audit_session_ids
Create Date: 2026-07-06
"""

from alembic import op


revision = "008_audit_proposal_severity_band"
down_revision = "007_widen_audit_session_ids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE audit_proposals ADD COLUMN IF NOT EXISTS severity_band INTEGER")
    op.execute("ALTER TABLE audit_proposals ADD COLUMN IF NOT EXISTS original_severity_band INTEGER")
    op.execute("ALTER TABLE audit_proposals DROP CONSTRAINT IF EXISTS valid_audit_proposal_severity_band")
    op.execute(
        "ALTER TABLE audit_proposals ADD CONSTRAINT valid_audit_proposal_severity_band "
        "CHECK ("
        "(severity_band IS NULL OR severity_band BETWEEN 1 AND 5) "
        "AND (original_severity_band IS NULL OR original_severity_band BETWEEN 1 AND 5)"
        ")"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE audit_proposals DROP CONSTRAINT IF EXISTS valid_audit_proposal_severity_band")
    op.execute("ALTER TABLE audit_proposals DROP COLUMN IF EXISTS original_severity_band")
    op.execute("ALTER TABLE audit_proposals DROP COLUMN IF EXISTS severity_band")

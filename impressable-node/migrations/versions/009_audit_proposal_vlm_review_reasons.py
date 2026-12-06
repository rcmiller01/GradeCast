"""Add structured VLM review reasons to audit proposals.

Revision ID: 009_audit_proposal_vlm_review_reasons
Revises: 008_audit_proposal_severity_band
Create Date: 2026-07-08
"""

from alembic import op


revision = "009_audit_vlm_review_reasons"
down_revision = "008_audit_proposal_severity_band"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE audit_proposals ADD COLUMN IF NOT EXISTS vlm_review_reasons JSONB")
    op.execute("ALTER TABLE audit_proposals ADD COLUMN IF NOT EXISTS original_vlm_review_reasons JSONB")


def downgrade() -> None:
    # Intentionally non-destructive: stored audit note/reason data is retained.
    pass

"""Preserve rejected-duplicate truth on audit proposal snapshots."""

from alembic import op
import sqlalchemy as sa


revision = "021_audit_rejected_duplicate"
down_revision = "020_physical_defect_link_graph"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("audit_proposals", sa.Column("rejection_reason", sa.String(40)))
    op.add_column("audit_proposals", sa.Column("duplicate_resolution", sa.String(30)))
    op.add_column(
        "audit_proposals",
        sa.Column("canonical_duplicate_audit_session_id", sa.String(512)),
    )
    op.add_column(
        "audit_proposals",
        sa.Column("canonical_duplicate_proposal_id", sa.String(100)),
    )
    op.create_check_constraint(
        "valid_audit_proposal_rejection_reason",
        "audit_proposals",
        "rejection_reason IS NULL OR rejection_reason IN "
        "('nothing_there', 'artwork', 'wrong_type', 'wrong_extent', "
        "'photo_artifact', 'rejected_duplicate', 'other')",
    )
    op.create_check_constraint(
        "valid_audit_proposal_duplicate_link",
        "audit_proposals",
        "(rejection_reason = 'rejected_duplicate' AND "
        "((duplicate_resolution = 'needs_canonical' AND "
        "canonical_duplicate_audit_session_id IS NULL AND "
        "canonical_duplicate_proposal_id IS NULL) OR "
        "(duplicate_resolution = 'linked' AND "
        "canonical_duplicate_audit_session_id IS NOT NULL AND "
        "canonical_duplicate_proposal_id IS NOT NULL))) OR "
        "((rejection_reason IS NULL OR rejection_reason <> 'rejected_duplicate') AND "
        "duplicate_resolution IS NULL AND "
        "canonical_duplicate_audit_session_id IS NULL AND "
        "canonical_duplicate_proposal_id IS NULL)",
    )
    op.create_check_constraint(
        "valid_audit_proposal_rejection_status",
        "audit_proposals",
        "rejection_reason IS NULL OR status = 'rejected'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "valid_audit_proposal_rejection_status",
        "audit_proposals",
        type_="check",
    )
    op.drop_constraint(
        "valid_audit_proposal_duplicate_link",
        "audit_proposals",
        type_="check",
    )
    op.drop_constraint(
        "valid_audit_proposal_rejection_reason",
        "audit_proposals",
        type_="check",
    )
    op.drop_column("audit_proposals", "canonical_duplicate_proposal_id")
    op.drop_column("audit_proposals", "canonical_duplicate_audit_session_id")
    op.drop_column("audit_proposals", "duplicate_resolution")
    op.drop_column("audit_proposals", "rejection_reason")

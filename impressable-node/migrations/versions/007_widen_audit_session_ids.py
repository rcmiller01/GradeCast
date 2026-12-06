"""Widen audit session ids for generated import batches.

Revision ID: 007_widen_audit_session_ids
Revises: 006_rl_group_state
Create Date: 2026-07-02
"""

from alembic import op
import sqlalchemy as sa


revision = "007_widen_audit_session_ids"
down_revision = "006_rl_group_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "audit_sessions",
        "audit_session_id",
        existing_type=sa.String(length=100),
        type_=sa.String(length=512),
        existing_nullable=False,
    )
    op.alter_column(
        "audit_proposals",
        "audit_session_id",
        existing_type=sa.String(length=100),
        type_=sa.String(length=512),
        existing_nullable=False,
    )
    op.alter_column(
        "audit_events",
        "audit_session_id",
        existing_type=sa.String(length=100),
        type_=sa.String(length=512),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "audit_events",
        "audit_session_id",
        existing_type=sa.String(length=512),
        type_=sa.String(length=100),
        existing_nullable=False,
    )
    op.alter_column(
        "audit_proposals",
        "audit_session_id",
        existing_type=sa.String(length=512),
        type_=sa.String(length=100),
        existing_nullable=False,
    )
    op.alter_column(
        "audit_sessions",
        "audit_session_id",
        existing_type=sa.String(length=512),
        type_=sa.String(length=100),
        existing_nullable=False,
    )

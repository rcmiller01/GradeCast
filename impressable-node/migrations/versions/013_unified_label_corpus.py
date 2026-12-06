"""Unified label corpus + gold v4 decision record.

WO-2026-07-26-C phase 3. The label corpus lived only as files scattered
across 76 pools under data/; the gold v4 completeness pass (Robert's
highest-provenance review, 524 covers) lived only in a single JSONL. This
migration gives both a durable home in Postgres so file and database are
mutual backups.

Storage is TIERED, not filtered: every unique annotation is stored and
`provenance_tier` is a column, so "gold" is a query
(`WHERE provenance_tier IN ('human_audit_owner','human_qa')`) rather than
a separate frozen extract that would drift from its source.

Revision ID: 013_unified_label_corpus
Revises: 012_repair_premium_grade_tables
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "013_unified_label_corpus"
down_revision = "012_repair_premium_grade_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "unified_images",
        sa.Column("sha256", sa.String(64), primary_key=True),
        # Representative path (highest resolution). The same bytes live at
        # up to 56 paths across pools, so every known path is retained.
        sa.Column("path", sa.Text, nullable=False),
        sa.Column("paths", postgresql.JSONB, nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("path_count", sa.Integer, nullable=False,
                  server_default=sa.text("1")),
        sa.Column("pool", sa.String(120), nullable=False),
        sa.Column("bytes", sa.BigInteger),
        sa.Column("width", sa.Integer),
        sa.Column("height", sa.Integer),
        sa.Column("megapixels", sa.Float),
        # Project perceptual hash (compile_gold_detection_set.perceptual_hash),
        # 16 hex chars. Variant groups link the same book view across
        # resolutions, so a 0.52 MP gold copy and its 7 MP original share one.
        sa.Column("phash", sa.String(32)),
        sa.Column("variant_group", sa.String(64), index=True),
        # Non-cover content that reached the corpus. sha256
        # 1429576dc43215d6... is a scraper "IMAGE NOT FOUND" starfield
        # stored under 28 different comic titles; 68 tear_chip labels were
        # drawn on it. Quarantined rather than deleted so the exclusion is
        # auditable and reversible.
        sa.Column("quarantined", sa.Boolean, nullable=False,
                  server_default=sa.text("false"), index=True),
        sa.Column("quarantine_reason", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("NOW()"), nullable=False),
    )
    op.create_index("ix_unified_images_path", "unified_images", ["path"])
    op.create_index("ix_unified_images_phash", "unified_images", ["phash"])

    op.create_table(
        "unified_labels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        # Cover identity: variant group where the image resolved, else the
        # filename stem. Two annotations on the same cover_entity + family
        # overlapping at IoU >= 0.5 were merged upstream.
        sa.Column("cover_entity", sa.String(160), nullable=False, index=True),
        sa.Column("family", sa.String(40), nullable=False, index=True),
        sa.Column("bbox_x", sa.Float, nullable=False),
        sa.Column("bbox_y", sa.Float, nullable=False),
        sa.Column("bbox_w", sa.Float, nullable=False),
        sa.Column("bbox_h", sa.Float, nullable=False),
        sa.Column("image_path", sa.Text),
        sa.Column("image_sha256", sa.String(64), index=True),
        sa.Column("provenance_tier", sa.String(30), nullable=False, index=True),
        # Set when the underlying image is quarantined; excluded from the
        # gold view but retained so the decision can be reviewed.
        sa.Column("quarantined", sa.Boolean, nullable=False,
                  server_default=sa.text("false"), index=True),
        # How many dataset versions contributed this annotation, and which.
        sa.Column("n_versions", sa.Integer, nullable=False),
        sa.Column("source_versions", postgresql.JSONB, nullable=False),
        # Pre-fold class names (spine_stress, spine_split, ...) so the
        # canonical fold stays reversible.
        sa.Column("original_classes", postgresql.JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("NOW()"), nullable=False),
        sa.CheckConstraint(
            "bbox_x >= 0 AND bbox_y >= 0 AND bbox_w > 0 AND bbox_h > 0 "
            "AND bbox_x + bbox_w <= 1.0001 AND bbox_y + bbox_h <= 1.0001",
            name="ck_unified_labels_box_in_frame",
        ),
        sa.CheckConstraint(
            "provenance_tier IN ('human_audit_owner','human_qa',"
            "'vlm_confirmed','model_only','app_user_correction')",
            name="ck_unified_labels_tier",
        ),
    )
    op.create_index("ix_unified_labels_family_tier", "unified_labels",
                    ["family", "provenance_tier"])

    op.create_table(
        "gold_v4_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("cover_key", sa.Text, nullable=False),
        sa.Column("image_sha256", sa.String(64), index=True),
        sa.Column("reviewer", sa.String(100), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("tier", sa.Integer),
        sa.Column("split", sa.String(20)),
        sa.Column("v3_box_count", sa.Integer),
        sa.Column("final_box_count", sa.Integer),
        sa.Column("changes", postgresql.JSONB),
        sa.Column("reason", sa.Text),
        sa.Column("elapsed_ms", sa.Integer),
        sa.Column("work_order", sa.String(60)),
        sa.Column("tool_version", sa.String(60)),
        sa.Column("schema_version", sa.String(80)),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True),
                  server_default=sa.text("NOW()"), nullable=False),
        # One decision per cover per reviewer; re-import is idempotent.
        sa.UniqueConstraint("cover_key", "reviewer", "recorded_at",
                            name="uq_gold_v4_decision"),
    )
    op.create_index("ix_gold_v4_decisions_cover", "gold_v4_decisions",
                    ["cover_key"])

    # Gold is a QUERY, not a frozen extract that would drift from source.
    op.execute("""
        CREATE VIEW gold_labels AS
        SELECT * FROM unified_labels
         WHERE provenance_tier IN ('human_audit_owner', 'human_qa')
           AND NOT quarantined
    """)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS gold_labels")
    op.drop_table("gold_v4_decisions")
    op.drop_table("unified_labels")
    op.drop_table("unified_images")

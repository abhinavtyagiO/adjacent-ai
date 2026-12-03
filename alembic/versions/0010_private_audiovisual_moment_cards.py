"""Store private frame evidence, audiovisual jobs and indexed moment revisions."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "media_visual_evidence",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("brand_id", sa.Uuid(), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("frames", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("observations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_visual_evidence_cache", "media_visual_evidence", ["brand_id", "cache_key"], unique=True
    )
    op.create_table(
        "media_understandings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("transcript_analysis_id", sa.Uuid(), nullable=True),
        sa.Column("transcript_revision", sa.Integer(), nullable=True),
        sa.Column("visual_id", sa.Uuid(), nullable=True),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("consent", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("audio_state", sa.String(length=24), nullable=False),
        sa.Column("moment_revision", sa.Integer(), nullable=True),
        sa.Column("diagnostics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','PARTIAL','FAILED')",
            name="media_understanding_status",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["media_assets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_id"], ["media_understandings.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["transcript_analysis_id"], ["media_analyses.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["visual_id"], ["media_visual_evidence.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_media_understandings_asset_id"), "media_understandings", ["asset_id"], unique=False
    )
    op.create_index(
        "ix_understanding_claim", "media_understandings", ["status", "created_at"], unique=False
    )
    op.create_index(
        "uq_understanding_active",
        "media_understandings",
        ["asset_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','RUNNING')"),
    )
    op.create_table(
        "media_moment_versions",
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(length=8), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("dialogue_evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("search_text", sa.Text(), nullable=False),
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple'::regconfig, search_text)", persisted=True),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["analysis_id"], ["media_understandings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("analysis_id", "revision", "key"),
    )
    op.create_index(
        "ix_media_moment_search",
        "media_moment_versions",
        ["search_vector"],
        unique=False,
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_media_moment_search", table_name="media_moment_versions", postgresql_using="gin"
    )
    op.drop_table("media_moment_versions")
    op.drop_index(
        "uq_understanding_active",
        table_name="media_understandings",
        postgresql_where=sa.text("status IN ('PENDING','RUNNING')"),
    )
    op.drop_index("ix_understanding_claim", table_name="media_understandings")
    op.drop_index(op.f("ix_media_understandings_asset_id"), table_name="media_understandings")
    op.drop_table("media_understandings")
    op.drop_index("uq_visual_evidence_cache", table_name="media_visual_evidence")
    op.drop_table("media_visual_evidence")

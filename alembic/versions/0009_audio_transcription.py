"""Add private analysis jobs, reusable transcripts and text correction history."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "machine_transcripts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_machine_transcript_key", "machine_transcripts", ["brand_id", "cache_key"], unique=True
    )
    op.create_table(
        "media_analyses",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "asset_id",
            sa.Uuid(),
            sa.ForeignKey("media_assets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("requested_stream_index", sa.Integer()),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("permissions", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "machine_id", sa.Uuid(), sa.ForeignKey("machine_transcripts.id", ondelete="CASCADE")
        ),
        sa.Column("transcript_revision", sa.Integer()),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("diagnostics", JSONB(), nullable=False),
        sa.Column("error", JSONB()),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')", name="media_analysis_status"
        ),
    )
    op.create_index("ix_media_analyses_asset_id", "media_analyses", ["asset_id"])
    op.create_index("ix_media_analysis_claim", "media_analyses", ["status", "created_at"])
    op.create_index(
        "uq_media_analysis_active",
        "media_analyses",
        ["asset_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','RUNNING')"),
    )
    op.create_table(
        "transcript_edits",
        sa.Column(
            "analysis_id",
            sa.Uuid(),
            sa.ForeignKey("media_analyses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("changes", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("transcript_edits")
    op.drop_table("media_analyses")
    op.drop_table("machine_transcripts")

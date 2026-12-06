"""Add media-aware creative runs, pinned plan revisions and VideoSpec v2.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_campaign_brand", "campaigns", ["id", "brand_id"])
    op.create_table(
        "creative_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("brand_id", sa.UUID(), nullable=False),
        sa.Column("campaign_id", sa.Uuid(), nullable=True),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("entry_point", sa.String(), nullable=False),
        sa.Column("brand_revision", sa.Integer(), nullable=False),
        sa.Column("brief_revision", sa.Integer(), nullable=True),
        sa.Column("request_key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("research", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("catalogue", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("diagnostics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(entry_point = 'ONBOARDING' AND campaign_id IS NULL AND brief_revision IS NULL) "
            "OR (entry_point = 'CAMPAIGN' AND campaign_id IS NOT NULL "
            "AND brief_revision IS NOT NULL)",
            name="creative_run_entry",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','FINISHED')", name="creative_run_status"
        ),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["campaign_id", "brand_id"],
            ["campaigns.id", "campaigns.brand_id"],
            name="creative_run_campaign_brand_fk",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["parent_id"], ["creative_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("brand_id", "request_key", name="uq_creative_run_request"),
    )
    op.create_index(
        "ix_creative_run_queue", "creative_runs", ["status", "created_at"], unique=False
    )
    op.create_index(op.f("ix_creative_runs_brand_id"), "creative_runs", ["brand_id"], unique=False)
    op.create_table(
        "creative_plan_revisions",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_key", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decision", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("approval", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name="creative_plan_revision_positive"),
        sa.ForeignKeyConstraint(["run_id"], ["creative_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("plan_id", "revision"),
        sa.UniqueConstraint(
            "run_id", "candidate_key", "revision", name="uq_creative_plan_candidate"
        ),
    )
    op.create_table(
        "creative_run_calls",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("input_digest", sa.String(), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["creative_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "stage"),
    )
    op.create_table(
        "creative_plan_media",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("slot", sa.String(), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=True),
        sa.Column("moment_revision", sa.Integer(), nullable=True),
        sa.Column("moment_key", sa.String(), nullable=True),
        sa.Column("source_hash", sa.String(), nullable=False),
        sa.Column("selection", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["analysis_id", "moment_revision", "moment_key"],
            [
                "media_moment_versions.analysis_id",
                "media_moment_versions.revision",
                "media_moment_versions.key",
            ],
            name="creative_plan_media_moment_fk",
            match="FULL",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["media_assets.id"],
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "revision"],
            ["creative_plan_revisions.plan_id", "creative_plan_revisions.revision"],
            name="creative_plan_media_plan_fk",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("plan_id", "revision", "slot"),
    )
    op.create_index(
        op.f("ix_creative_plan_media_asset_id"), "creative_plan_media", ["asset_id"], unique=False
    )
    op.add_column("render_jobs", sa.Column("request_key", sa.String(length=100), nullable=True))
    op.create_unique_constraint("uq_render_request", "render_jobs", ["spec_id", "request_key"])
    op.add_column(
        "video_specs", sa.Column("schema_version", sa.Integer(), server_default="1", nullable=False)
    )
    op.add_column("video_specs", sa.Column("plan_id", sa.UUID(), nullable=True))
    op.add_column("video_specs", sa.Column("plan_revision", sa.Integer(), nullable=True))
    op.alter_column("video_specs", "concept_id", existing_type=sa.UUID(), nullable=True)
    op.alter_column("video_specs", "campaign_id", existing_type=sa.UUID(), nullable=True)
    op.create_unique_constraint(
        "uq_video_spec_plan_revision", "video_specs", ["plan_id", "plan_revision"]
    )
    op.create_foreign_key(
        "video_spec_plan_fk",
        "video_specs",
        "creative_plan_revisions",
        ["plan_id", "plan_revision"],
        ["plan_id", "revision"],
        ondelete="CASCADE",
        match="FULL",
    )

    op.create_check_constraint(
        "video_spec_version_owner",
        "video_specs",
        "(schema_version = 1 AND plan_id IS NULL AND concept_id IS NOT NULL "
        "AND campaign_id IS NOT NULL) OR (schema_version = 2 AND plan_id IS NOT NULL "
        "AND concept_id IS NULL AND campaign_id IS NULL)",
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM creative_runs)")):
        raise RuntimeError("Export and remove creative runs before downgrading schema 0012")
    op.drop_constraint("video_spec_version_owner", "video_specs", type_="check")
    op.drop_constraint("video_spec_plan_fk", "video_specs", type_="foreignkey")
    op.drop_constraint("uq_video_spec_plan_revision", "video_specs", type_="unique")
    op.alter_column("video_specs", "campaign_id", existing_type=sa.UUID(), nullable=False)
    op.alter_column("video_specs", "concept_id", existing_type=sa.UUID(), nullable=False)
    op.drop_column("video_specs", "plan_revision")
    op.drop_column("video_specs", "plan_id")
    op.drop_column("video_specs", "schema_version")
    op.drop_constraint("uq_render_request", "render_jobs", type_="unique")
    op.drop_column("render_jobs", "request_key")
    op.drop_index(op.f("ix_creative_plan_media_asset_id"), table_name="creative_plan_media")
    op.drop_table("creative_plan_media")
    op.drop_table("creative_run_calls")
    op.drop_table("creative_plan_revisions")
    op.drop_index(op.f("ix_creative_runs_brand_id"), table_name="creative_runs")
    op.drop_index("ix_creative_run_queue", table_name="creative_runs")
    op.drop_table("creative_runs")
    op.drop_constraint("uq_campaign_brand", "campaigns", type_="unique")

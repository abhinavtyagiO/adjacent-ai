"""Store the automatic video preparation queue and its render links."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "production_jobs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "concept_id",
            sa.UUID(),
            sa.ForeignKey("creative_concepts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("parent_id", sa.UUID(), sa.ForeignKey("production_jobs.id", ondelete="SET NULL")),
        sa.Column("video_spec_id", sa.UUID(), sa.ForeignKey("video_specs.id", ondelete="SET NULL")),
        sa.Column(
            "render_job_id",
            sa.UUID(),
            sa.ForeignKey("render_jobs.id", ondelete="SET NULL"),
            unique=True,
        ),
        sa.Column("concept_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("inputs", postgresql.JSONB(), nullable=False),
        sa.Column("diagnostics", postgresql.JSONB(), nullable=False),
        sa.Column("error", postgresql.JSONB()),
        sa.Column("lease_token", sa.UUID()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','SUCCEEDED','FAILED')", name="production_job_status"
        ),
    )
    op.create_index("ix_production_concept", "production_jobs", ["concept_id", "created_at"])
    op.create_index("ix_production_claim", "production_jobs", ["status", "created_at"])
    op.create_index(
        "uq_active_production",
        "production_jobs",
        ["concept_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING','RUNNING')"),
    )


def downgrade():
    op.drop_table("production_jobs")

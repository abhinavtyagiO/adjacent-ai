"""Add durable organic Reel publication jobs."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reel_publications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("render_id", sa.Uuid(), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        *[
            sa.Column(name, sa.String(), nullable=False)
            for name in ("account_id", "username", "caption", "timezone", "status")
        ],
        sa.Column("schedule_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True)),
        sa.Column("release", JSONB(), nullable=False),
        sa.Column("authorization", JSONB(), nullable=False),
        *[
            sa.Column(name, sa.String())
            for name in ("container_id", "media_id", "permalink", "error_code")
        ],
        sa.Column("polls", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "brand_id", "request_id"),
    )
    op.create_index("ix_reel_dispatch", "reel_publications", ["status", "next_at"])
    op.create_index(
        "ix_reel_brand", "reel_publications", ["workspace_id", "brand_id", "created_at"]
    )
    op.create_index(
        "uq_reel_active_target",
        "reel_publications",
        ["workspace_id", "brand_id", "render_id", "account_id"],
        unique=True,
        postgresql_where=sa.text("status NOT IN ('CANCELLED','FAILED','MISSED')"),
    )


def downgrade():
    op.drop_table("reel_publications")

"""Track paused Meta advertisement preparation and delivery authorization."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "meta_advertisements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("configuration_hash", sa.String(), nullable=False),
        *(
            sa.Column(name, postgresql.JSONB(), nullable=False)
            for name in ("configuration", "release", "remote", "approval")
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("pending", sa.String()),
        sa.Column("error_code", sa.String()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("workspace_id", "brand_id", "request_id"),
    )
    op.create_index("ix_meta_ads_next", "meta_advertisements", ["status", "next_at"])
    op.create_index(
        "uq_meta_ads_configuration",
        "meta_advertisements",
        ["workspace_id", "brand_id", "configuration_hash"],
        unique=True,
        postgresql_where=sa.text("status <> 'REJECTED'"),
    )


def downgrade():
    op.drop_table("meta_advertisements")

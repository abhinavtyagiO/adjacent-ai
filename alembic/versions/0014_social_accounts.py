"""Keep expiring OAuth attempts and confirmed connections separate."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "social_login_attempts",
        sa.Column("workspace_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("id", sa.Uuid(), unique=True, nullable=False),
        sa.Column("session_hash", sa.String(), nullable=False),
        sa.Column("config_hash", sa.String(), nullable=False),
        sa.Column("state_hash", sa.String(), unique=True),
        sa.Column("ticket_hash", sa.String()),
        sa.Column("reconnect_id", sa.Uuid()),
        sa.Column("payload", sa.LargeBinary()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_social_login_attempts_expires_at", "social_login_attempts", ["expires_at"])
    op.create_table(
        "social_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("account_id", sa.String(), nullable=False),
        sa.Column("credential", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workspace_id", "brand_id", "provider", "account_id"),
    )


def downgrade():
    op.drop_table("social_connections")
    op.drop_table("social_login_attempts")

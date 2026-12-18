"""Add operator records without changing any existing acquisitions or drafts."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0018"
down_revision = "0017"


def upgrade():
    for name, extra in [
        (
            "creators",
            [
                sa.Column("version", sa.Integer, nullable=False),
                sa.Column("state", sa.String, nullable=False),
            ],
        ),
        ("hooks", []),
        (
            "generation",
            [
                sa.Column("status", sa.String, nullable=False, index=True),
                sa.Column("fingerprint", sa.String, nullable=False),
            ],
        ),
        (
            "observations",
            [
                sa.Column("plan_id", sa.Uuid, nullable=False),
                sa.Column("revision", sa.Integer, nullable=False),
                sa.ForeignKeyConstraint(
                    ["plan_id", "revision"],
                    ["creative_plan_revisions.plan_id", "creative_plan_revisions.revision"],
                    ondelete="CASCADE",
                ),
            ],
        ),
    ]:
        op.create_table(
            "ugc_" + name,
            sa.Column("key", sa.String, primary_key=True),
            sa.Column("data", JSONB, nullable=False),
            sa.Column("updated", sa.DateTime(timezone=True), nullable=False),
            *extra,
        )


def downgrade():
    for name in ("observations", "generation", "hooks", "creators"):
        op.drop_table("ugc_" + name)

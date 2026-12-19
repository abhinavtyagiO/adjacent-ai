"""Separate post research from generation-ready structures."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0019"
down_revision = "0018"


def upgrade():
    for name, extra in [
        ("ugc_research_patterns", []),
        (
            "ugc_hook_references",
            [
                sa.Column(
                    "pattern",
                    sa.String,
                    sa.ForeignKey("ugc_research_patterns.key"),
                    nullable=False,
                    index=True,
                ),
                sa.Column("latest", sa.Date, nullable=False),
            ],
        ),
    ]:
        op.create_table(
            name,
            sa.Column("key", sa.String, primary_key=True),
            sa.Column("data", JSONB, nullable=False),
            sa.Column("updated", sa.DateTime(timezone=True), nullable=False),
            *extra,
        )
    op.create_table(
        "ugc_hook_metrics",
        sa.Column(
            "reference", sa.String, sa.ForeignKey("ugc_hook_references.key"), primary_key=True
        ),
        sa.Column("observed", sa.Date, primary_key=True),
        sa.Column("data", JSONB, nullable=False),
    )


def downgrade():
    for name in ("ugc_hook_metrics", "ugc_hook_references", "ugc_research_patterns"):
        op.drop_table(name)

"""Record private render policy decisions and recommendation feedback separately."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("private_render_decision", "feedback"):
        op.add_column("creative_plan_revisions", sa.Column(name, postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    for name in ("feedback", "private_render_decision"):
        op.drop_column("creative_plan_revisions", name)

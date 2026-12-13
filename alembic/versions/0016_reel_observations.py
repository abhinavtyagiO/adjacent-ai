"""Record Reel processing latency and the Instagram media timestamp."""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "reel_publications", sa.Column("preparation_started_at", sa.DateTime(timezone=True))
    )
    op.add_column("reel_publications", sa.Column("processing_ms", sa.Integer()))
    op.add_column("reel_publications", sa.Column("published_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("reel_publications", "published_at")
    op.drop_column("reel_publications", "processing_ms")
    op.drop_column("reel_publications", "preparation_started_at")

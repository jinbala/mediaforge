"""Persist account-specific Amazon monitor thresholds."""

import sqlalchemy as sa
from alembic import op

revision = "mfmonitorthreshold01"
down_revision = "mfproductimport01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("amazon_monitors", sa.Column("thresholds", sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("amazon_monitors", "thresholds")

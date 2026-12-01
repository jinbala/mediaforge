"""Persist generation pause and cancellation controls."""

import sqlalchemy as sa
from alembic import op

revision = "mfjobcontrol01"
down_revision = "8b29assetreviews"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("control_state", sa.String(16), nullable=False, server_default="active"))


def downgrade():
    op.drop_column("jobs", "control_state")

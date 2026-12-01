"""Persist per-version human review and delivery selection."""

import sqlalchemy as sa
from alembic import op

revision = "8b29assetreviews"
down_revision = "8b29amazonmonitors"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "asset_reviews",
        sa.Column("asset_id", sa.Uuid(), sa.ForeignKey("assets.asset_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("final", sa.Boolean(), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("asset_reviews")

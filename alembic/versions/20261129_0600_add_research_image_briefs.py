"""Persist versioned image briefs for research runs."""

import sqlalchemy as sa
from alembic import op

revision = "mfresearchbrief01"
down_revision = "mfjobcontrol01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_image_briefs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("amazon_research_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_attempt", sa.Integer(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("target_sku", sa.String(255), nullable=False),
        sa.Column("brief", sa.Text(), nullable=False),
        sa.Column("image_references", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("uq_research_image_brief_version", "research_image_briefs", ["run_id", "version"], unique=True)


def downgrade() -> None:
    op.drop_table("research_image_briefs")

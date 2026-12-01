"""Persist Amazon monitoring targets and samples."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "8b29amazonmonitors"
down_revision = "8b28amazonresearch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "amazon_monitors",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "tenant_id",
            UUID(as_uuid=True),
            sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("asin", sa.String(10), nullable=False),
        sa.Column("keyword", sa.String(100), nullable=False),
        sa.Column("keyword_key", sa.String(300), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", UUID(as_uuid=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "tenant_id", "user_id", "asin", "keyword_key", name="uq_amazon_monitor_target"
        ),
    )
    op.create_index("ix_amazon_monitor_due", "amazon_monitors", ["enabled", "next_at"])
    op.create_table(
        "amazon_monitor_samples",
        sa.Column(
            "monitor_id",
            UUID(as_uuid=True),
            sa.ForeignKey("amazon_monitors.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("observation", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("amazon_monitor_samples")
    op.drop_table("amazon_monitors")

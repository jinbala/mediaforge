"""Persist account-owned selection candidates and tool projects."""

import sqlalchemy as sa
from alembic import op

revision = "mfresearchworkspace01"
down_revision = "mfmonitorthreshold01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_workspace_entries",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("key", sa.String(180), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_research_workspace_recent", "research_workspace_entries", ["tenant_id", "user_id", "kind", "updated_at"])


def downgrade() -> None:
    op.drop_table("research_workspace_entries")

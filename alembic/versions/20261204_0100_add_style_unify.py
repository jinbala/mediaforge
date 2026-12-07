"""Persist style unification jobs and their per-image queue state."""

import sqlalchemy as sa

from alembic import op

revision = "mfstyleunify01"
down_revision = "mfrecolor01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "style_unify_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(36), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_style_unify_submission"),
    )
    op.create_index(
        "ix_style_unify_workspace_created", "style_unify_jobs", ["tenant_id", "created_at"]
    )
    op.create_index(
        "ix_style_unify_active", "style_unify_jobs", ["active", "created_at"],
        postgresql_where=sa.text("active"),
    )


def downgrade() -> None:
    op.drop_index("ix_style_unify_active", table_name="style_unify_jobs")
    op.drop_index("ix_style_unify_workspace_created", table_name="style_unify_jobs")
    op.drop_table("style_unify_jobs")

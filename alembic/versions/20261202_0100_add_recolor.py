"""Persist isolated recolor jobs, versions and idempotent operations."""

import sqlalchemy as sa

from alembic import op

revision = "mfrecolor01"
down_revision = "mfproductnote01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column("gallery_image_sources", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "recolor_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("submission_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "submission_key", name="uq_recolor_submission"),
    )
    op.create_index("ix_recolor_workspace_created", "recolor_jobs", ["tenant_id", "created_at"])
    op.create_table(
        "recolor_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(),
            sa.ForeignKey("recolor_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("color_id", sa.String(48), nullable=False),
        sa.Column("slot_id", sa.String(48), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("trial_version_id", sa.Uuid()),
        sa.Column("previous_version_id", sa.Uuid()),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("model_used", sa.String(255)),
        sa.Column("file_key", sa.Text()),
        sa.Column("error", sa.Text()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("review", sa.JSON()),
        sa.Column("is_final", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "job_id", "kind", "color_id", "slot_id", "version", name="uq_recolor_version"
        ),
    )
    op.create_index("ix_recolor_version_queue", "recolor_versions", ["status", "created_at"])
    op.create_table(
        "recolor_operations",
        sa.Column(
            "job_id",
            sa.Uuid(),
            sa.ForeignKey("recolor_jobs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("recolor_operations")
    op.drop_index("ix_recolor_version_queue", table_name="recolor_versions")
    op.drop_table("recolor_versions")
    op.drop_index("ix_recolor_workspace_created", table_name="recolor_jobs")
    op.drop_table("recolor_jobs")
    op.drop_column("products", "gallery_image_sources")

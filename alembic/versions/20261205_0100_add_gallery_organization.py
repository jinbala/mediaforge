"""Add workspace gallery folders and durable template generation receipts."""

import sqlalchemy as sa

from alembic import op

revision = "mfgalleryorg01"
down_revision = "mfstyleunify01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gallery_folders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_gallery_folder_name"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_gallery_folder_workspace_id"),
    )
    op.create_table(
        "gallery_folder_items",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(12), primary_key=True),
        sa.Column("image_id", sa.Uuid(), primary_key=True),
        sa.Column("folder_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "folder_id"], ["gallery_folders.tenant_id", "gallery_folders.id"],
            ondelete="CASCADE", name="fk_gallery_item_workspace_folder",
        ),
    )
    op.create_index("ix_gallery_folder_items", "gallery_folder_items", ["tenant_id", "folder_id"])
    op.create_table(
        "gallery_template_batches",
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("created_by", sa.Uuid(), primary_key=True),
        sa.Column("idempotency_key", sa.Uuid(), primary_key=True),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("gallery_template_batches")
    op.drop_index("ix_gallery_folder_items", table_name="gallery_folder_items")
    op.drop_table("gallery_folder_items")
    op.drop_table("gallery_folders")

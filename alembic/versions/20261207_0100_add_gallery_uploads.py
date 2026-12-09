"""Persist standalone images imported into the workspace gallery."""

import sqlalchemy as sa
from alembic import op

revision = "mfgalleryuploads01"
down_revision = "mfgalleryshared01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gallery_uploads",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("object_key", sa.Text(), nullable=False, unique=True),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_gallery_upload_tenant_created", "gallery_uploads", ["tenant_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_gallery_upload_tenant_created", table_name="gallery_uploads")
    op.drop_table("gallery_uploads")

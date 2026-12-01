"""Persist product import receipts and image checkpoints."""

import sqlalchemy as sa
from alembic import op

revision = "mfproductimport01"
down_revision = "mfresearchbrief01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "product_import_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_product_import_tenant_created", "product_import_batches", ["tenant_id", "created_at"])
    op.create_table(
        "product_import_rows",
        sa.Column("batch_id", sa.Uuid(), sa.ForeignKey("product_import_batches.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("sku", sa.String(255), primary_key=True),
        sa.Column("row_number", sa.Integer(), nullable=False),
        sa.Column("inputs", sa.JSON(), nullable=False),
        sa.Column("stored_images", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("issue", sa.Text(), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_product_import_row_status", "product_import_rows", ["status", "lease_until"])


def downgrade() -> None:
    op.drop_table("product_import_rows")
    op.drop_table("product_import_batches")

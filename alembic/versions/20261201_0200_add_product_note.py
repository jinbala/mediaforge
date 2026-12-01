"""Add tenant-editable product identification notes."""

import sqlalchemy as sa
from alembic import op

revision = "mfproductnote01"
down_revision = "mfproducttitle01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("product_note", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("products", "product_note")

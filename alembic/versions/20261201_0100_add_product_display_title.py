"""Add tenant-editable product display titles."""

import sqlalchemy as sa
from alembic import op

revision = "mfproducttitle01"
down_revision = "mfuserroles01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("display_title", sa.String(160), nullable=True))


def downgrade() -> None:
    op.drop_column("products", "display_title")

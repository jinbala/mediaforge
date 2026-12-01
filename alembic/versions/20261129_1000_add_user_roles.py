"""Give workspace accounts explicit generation and approval roles."""

import sqlalchemy as sa
from alembic import op

revision = "mfuserroles01"
down_revision = "mfresearchworkspace01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(20), nullable=False, server_default="admin"))
    op.create_check_constraint("ck_users_workspace_role", "users", "role IN ('admin', 'operator', 'reviewer')")
    op.add_column("tenant_image_providers", sa.Column("effective_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("tenant_image_providers", "effective_at")
    op.drop_constraint("ck_users_workspace_role", "users", type_="check")
    op.drop_column("users", "role")

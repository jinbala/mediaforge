"""Add gallery trash and shared folders for style unification jobs."""

import sqlalchemy as sa

from alembic import op

revision = "mfgalleryshared01"
down_revision = "mfgalleryorg01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gallery_trash_items",
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("kind", sa.String(12), primary_key=True),
        sa.Column("image_id", sa.Uuid(), primary_key=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("style_unify_jobs", sa.Column("gallery_folder_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_style_unify_gallery_folder", "style_unify_jobs", "gallery_folders",
        ["gallery_folder_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index(
        "ix_style_unify_workspace_folder", "style_unify_jobs", ["tenant_id", "gallery_folder_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_style_unify_workspace_folder", table_name="style_unify_jobs")
    op.drop_constraint("fk_style_unify_gallery_folder", "style_unify_jobs", type_="foreignkey")
    op.drop_column("style_unify_jobs", "gallery_folder_id")
    op.drop_table("gallery_trash_items")

from sqlalchemy import and_, select

from mediaforge.db.tables import GalleryTrashItemTable

trash_items = GalleryTrashItemTable.__table__


def trash_key(tenant_id, kind, image_id):
    return and_(
        trash_items.c.tenant_id == tenant_id,
        trash_items.c.kind == kind,
        trash_items.c.image_id == image_id,
    )


def is_trashed(tenant_id, kind, image_id):
    return (
        select(1).where(trash_key(tenant_id, kind, image_id)).correlate_except(trash_items).exists()
    )

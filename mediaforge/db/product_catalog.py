from uuid import UUID

from sqlalchemy import and_, or_, select

from mediaforge.db.engine import get_engine
from mediaforge.db.tables import HiddenPublicProductTable, ProductTable


def product_scope(scope: str, tenant_id: UUID):
    table = ProductTable.__table__
    private = and_(table.c.visibility == "private", table.c.tenant_id == tenant_id)
    if scope == "private":
        return private
    hidden_table = HiddenPublicProductTable.__table__
    hidden = select(hidden_table.c.document_id).where(
        hidden_table.c.tenant_id == tenant_id,
        hidden_table.c.document_id == table.c.document_id,
    ).exists()
    if scope == "hidden":
        return and_(table.c.visibility == "global", hidden)
    public = and_(table.c.visibility == "global", ~hidden)
    return or_(public, private) if scope == "all" else public


async def find_visible_products(
    tenant_id: UUID, *, document_id: str | None = None, sku_code: str | None = None,
) -> list[dict]:
    table = ProductTable.__table__
    lookup = table.c.document_id == document_id if document_id else table.c.sku_code == sku_code
    async with get_engine().connect() as connection:
        rows = await connection.execute(select(table).where(product_scope("all", tenant_id), lookup).limit(2))
        return [dict(row) for row in rows.mappings()]

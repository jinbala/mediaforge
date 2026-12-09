import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from loguru import logger
from pydantic import BaseModel, Field, StringConstraints, field_serializer
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from mediaforge.config import get_settings
from mediaforge.db.engine import get_engine
from mediaforge.db.product_catalog import find_visible_products, product_scope as _product_scope
from mediaforge.db.redis_client import get_redis
from mediaforge.db.tables import HiddenPublicProductTable, ProductTable
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.models.tenant import Tenant
from mediaforge.rag.cached_retriever import invalidate_tenant_rag_cache
from mediaforge.rag.factory import get_vector_store

router = APIRouter(prefix="/api/v1/products")
ProductScope = Literal["all", "global", "private", "hidden"]


class ProductResponse(BaseModel):
    document_id: str
    sku_code: str
    display_title: str | None = None
    product_note: str | None = None
    visibility: str
    source_type: str
    category: str
    style: str
    color: str
    material: str
    season: str
    description: str
    sales_count: int
    price: Decimal | None
    image_url: str
    gallery_image_urls: list[str] = Field(default_factory=list)
    gallery_image_sources: list[dict] = Field(default_factory=list)
    index_status: str
    index_error: str | None
    indexed_at: datetime | None
    updated_at: datetime
    hidden: bool = False

    @field_serializer("product_note")
    def serialize_product_note(self, product_note: str | None) -> str | None:
        return product_note if self.visibility == "private" else None


class ProductListResponse(BaseModel):
    products: list[ProductResponse]
    total: int
    page: int
    page_size: int


class ProductCategoriesResponse(BaseModel):
    categories: list[str]


class ProductFiltersResponse(BaseModel):
    categories: list[str]
    styles: list[str]
    colors: list[str]


class ProductSummaryResponse(BaseModel):
    global_count: int
    private_count: int
    indexing_count: int
    failed_count: int


class PublicProductVisibility(BaseModel):
    hidden: bool


class ProductTitleResponse(BaseModel):
    display_title: str | None


class ProductTitleUpdate(BaseModel):
    document_id: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")
    display_title: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=160, pattern=r"^[^\x00]*$")
    ] | None


class ProductNoteResponse(BaseModel):
    product_note: str | None


class ProductNoteUpdate(BaseModel):
    document_id: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")
    product_note: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^[^\x00]*$")
    ] | None


class ProductPhotoUpdate(BaseModel):
    document_id: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")
    url: str = Field(min_length=1, max_length=2048)


class ProductPhotosResponse(BaseModel):
    gallery_image_urls: list[str]


@router.get("/lookup", response_model=ProductResponse)
async def lookup_product(
    document_id: str | None = Query(None, max_length=512),
    sku_code: str | None = Query(None, max_length=255),
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductResponse:
    if not (document_id or sku_code):
        raise HTTPException(status_code=422, detail="请选择一条商品记录")
    rows = await find_visible_products(tenant.tenant_id, document_id=document_id, sku_code=sku_code)
    if len(rows) > 1:
        raise HTTPException(status_code=409, detail="存在同编码商品，请从商品库选择具体记录")
    if not rows:
        raise HTTPException(status_code=404, detail="商品已隐藏、移除或不可访问，请重新选择")
    return ProductResponse(**rows[0])


@router.get("", response_model=ProductListResponse)
async def list_products(
    scope: ProductScope = "all",
    limit: int = Query(default=200, ge=1, le=500),
    q: str | None = Query(default=None, max_length=100),
    category: str | None = Query(default=None, max_length=100),
    style: str | None = Query(default=None, max_length=100),
    color: str | None = Query(default=None, max_length=100),
    index_status: str | None = Query(default=None, pattern="^(indexed|indexing|pending|failed)$"),
    sort: str = Query(default="updated_desc", pattern="^(created_desc|updated_desc|sales_desc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int | None = Query(default=None, ge=1, le=100),
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductListResponse:
    table = ProductTable.__table__
    condition = _product_scope(scope, tenant.tenant_id)

    if q and q.strip():
        pattern = f"%{q.strip()}%"
        condition = and_(
            condition,
            or_(
                table.c.sku_code.ilike(pattern),
                table.c.display_title.ilike(pattern),
                and_(_product_scope("private", tenant.tenant_id), table.c.product_note.ilike(pattern)),
                table.c.description.ilike(pattern),
                table.c.category.ilike(pattern),
                table.c.style.ilike(pattern),
                table.c.color.ilike(pattern),
            ),
        )
    if category and category.strip():
        condition = and_(condition, table.c.category == category.strip())
    if style and style.strip():
        condition = and_(condition, table.c.style == style.strip())
    if color and color.strip():
        condition = and_(condition, table.c.color == color.strip())
    if index_status:
        condition = and_(condition, table.c.index_status == index_status)

    effective_page_size = page_size or limit
    if sort == "created_desc":
        order_by = (table.c.created_at.desc().nulls_last(), table.c.document_id)
    elif sort == "sales_desc":
        order_by = (table.c.sales_count.desc(),)
    else:
        order_by = (table.c.updated_at.desc(),)

    async with get_engine().connect() as connection:
        total = int(
            (
                await connection.execute(
                    select(func.count()).select_from(table).where(condition)
                )
            ).scalar_one()
        )
        result = await connection.execute(
            select(table)
            .where(condition)
            .order_by(*order_by)
            .limit(effective_page_size)
            .offset((page - 1) * effective_page_size)
        )
    return ProductListResponse(
        products=[ProductResponse(**dict(row), hidden=scope == "hidden") for row in result.mappings()],
        total=total,
        page=page,
        page_size=effective_page_size,
    )


@router.get("/categories", response_model=ProductCategoriesResponse)
async def product_categories(
    scope: ProductScope = "all",
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductCategoriesResponse:
    table = ProductTable.__table__
    condition = _product_scope(scope, tenant.tenant_id)
    async with get_engine().connect() as connection:
        result = await connection.execute(
            select(table.c.category)
            .where(condition, table.c.category != "")
            .distinct()
            .order_by(table.c.category)
        )
    return ProductCategoriesResponse(categories=list(result.scalars().all()))


@router.get("/filters", response_model=ProductFiltersResponse)
async def product_filters(
    scope: ProductScope = "all",
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductFiltersResponse:
    table = ProductTable.__table__
    condition = _product_scope(scope, tenant.tenant_id)
    async with get_engine().connect() as connection:
        values = {}
        for name in ("category", "style", "color"):
            column = getattr(table.c, name)
            result = await connection.execute(
                select(column).where(condition, column != "").distinct().order_by(column)
            )
            values[f"{name}s" if name != "category" else "categories"] = list(result.scalars().all())
    return ProductFiltersResponse(**values)


@router.get("/summary", response_model=ProductSummaryResponse)
async def product_summary(
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductSummaryResponse:
    table = ProductTable.__table__
    visible = _product_scope("all", tenant.tenant_id)
    async with get_engine().connect() as connection:
        row = (
            await connection.execute(
                select(
                    func.count().filter(table.c.visibility == "global").label("global_count"),
                    func.count().filter(table.c.visibility == "private").label("private_count"),
                    func.count()
                    .filter(table.c.index_status.in_(["pending", "indexing"]))
                    .label("indexing_count"),
                    func.count().filter(table.c.index_status == "failed").label("failed_count"),
                ).where(visible)
            )
        ).mappings().one()
    return ProductSummaryResponse(**dict(row))


@router.put("/title", response_model=ProductTitleResponse)
async def update_product_title(
    payload: ProductTitleUpdate,
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductTitleResponse:
    table = ProductTable.__table__
    display_title = payload.display_title or None
    async with get_engine().begin() as connection:
        updated_id = await connection.scalar(
            table.update()
            .where(
                table.c.document_id == payload.document_id,
                _product_scope("private", tenant.tenant_id),
            )
            .values(display_title=display_title)
            .returning(table.c.document_id)
        )
        if updated_id is None:
            raise HTTPException(404, "找不到可修改标题的企业商品。")
    return ProductTitleResponse(display_title=display_title)


@router.put("/note", response_model=ProductNoteResponse)
async def update_product_note(
    payload: ProductNoteUpdate,
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductNoteResponse:
    table = ProductTable.__table__
    product_note = payload.product_note or None
    async with get_engine().begin() as connection:
        updated_id = await connection.scalar(
            table.update()
            .where(
                table.c.document_id == payload.document_id,
                _product_scope("private", tenant.tenant_id),
            )
            .values(product_note=product_note)
            .returning(table.c.document_id)
        )
        if updated_id is None:
            raise HTTPException(404, "找不到可修改备注的企业商品。")
    return ProductNoteResponse(product_note=product_note)


@router.put("/photos", response_model=ProductPhotosResponse)
async def add_product_photo(
    payload: ProductPhotoUpdate,
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductPhotosResponse:
    settings = get_settings()
    public_base = settings.minio_public_base_url.rstrip("/") or "/api/v1/files"
    upload_prefix = f"{public_base}/uploads/{tenant.tenant_id}/"
    filename = payload.url.removeprefix(upload_prefix)
    is_valid_upload = payload.url.startswith(upload_prefix) and re.fullmatch(
        r"[0-9a-f]{32}\.(?:jpg|png|webp)", filename
    )
    if not is_valid_upload:
        raise HTTPException(422, "只能添加当前工作区刚上传的图片。")

    table = ProductTable.__table__
    async with get_engine().begin() as connection:
        row = (
            await connection.execute(
                select(table.c.gallery_image_urls)
                .where(
                    table.c.document_id == payload.document_id,
                    _product_scope("private", tenant.tenant_id),
                )
                .with_for_update()
            )
        ).first()
        if row is None:
            raise HTTPException(404, "找不到可修改相册的企业商品。")
        gallery = list(row.gallery_image_urls or [])
        if payload.url not in gallery:
            gallery.append(payload.url)
            await connection.execute(
                table.update()
                .where(
                    table.c.document_id == payload.document_id,
                    _product_scope("private", tenant.tenant_id),
                )
                .values(gallery_image_urls=gallery, updated_at=func.now())
            )
    return ProductPhotosResponse(gallery_image_urls=gallery)


@router.put("/visibility/{document_id:path}", status_code=204)
async def set_public_product_visibility(
    document_id: str,
    visibility: PublicProductVisibility,
    tenant: Tenant = Depends(get_tenant_only),
) -> None:
    table = ProductTable.__table__
    hidden = HiddenPublicProductTable.__table__
    async with get_engine().begin() as connection:
        public_id = await connection.scalar(select(table.c.document_id).where(
            table.c.document_id == document_id, table.c.visibility == "global"
        ))
        if public_id is None:
            raise HTTPException(404, "找不到该公共商品。")

        if visibility.hidden:
            await connection.execute(
                insert(hidden).values(tenant_id=tenant.tenant_id, document_id=public_id)
                .on_conflict_do_nothing()
            )
        else:
            await connection.execute(hidden.delete().where(
                hidden.c.tenant_id == tenant.tenant_id, hidden.c.document_id == public_id
            ))


@router.delete("/{document_id:path}", status_code=204)
async def delete_product(
    document_id: str,
    tenant: Tenant = Depends(get_tenant_only),
) -> None:
    table = ProductTable.__table__
    owned = and_(table.c.document_id == document_id, _product_scope("private", tenant.tenant_id))
    async with get_engine().begin() as connection:
        index_status = (
            await connection.execute(
                select(table.c.index_status).where(owned).with_for_update()
            )
        ).scalar_one_or_none()
        if index_status is None:
            raise HTTPException(404, "找不到可删除的企业商品。")
        if index_status in {"pending", "indexing"}:
            raise HTTPException(409, "该商品正在建立索引，请稍后再删除。")

        try:
            await get_vector_store().delete(document_id)
            await invalidate_tenant_rag_cache(await get_redis(), str(tenant.tenant_id))
        except Exception as exc:
            logger.exception("Failed to remove product {} from search", document_id)
            raise HTTPException(503, "商品搜索索引暂时无法清理，请稍后重试。") from exc
        await connection.execute(table.delete().where(owned))

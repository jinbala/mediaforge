import asyncio
from datetime import UTC, datetime
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import JSON, String, Uuid, and_, cast, func, literal, or_, select, tuple_, union_all
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from PIL import Image

from mediaforge.db.engine import get_engine
from mediaforge.db.gallery_trash import is_trashed, trash_items, trash_key
from mediaforge.db.tables import (
    AssetReviewTable,
    AssetStatus,
    AssetTable,
    GalleryFolderItemTable,
    GalleryFolderTable,
    GalleryUploadTable,
    JobTable,
    RecolorJobTable,
    RecolorVersionTable,
    StyleUnifyJobTable,
    TenantTable,
)
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.models.job import DETAIL_VARIANTS, GALLERY_TEMPLATE_OUTPUTS, OutputType
from mediaforge.models.tenant import Tenant
from mediaforge.storage import get_storage

router = APIRouter(prefix="/api/v1/gallery", tags=["gallery"])
TenantDep = Annotated[Tenant, Depends(get_tenant_only)]
FolderFilter = Literal["all", "unfiled", "trash"] | UUID
MAX_PAGE_SIZE = 100
MAX_MOVE_ITEMS = 100
MAX_TRASH_ITEMS = 100
MAX_GALLERY_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_GALLERY_UPLOAD_PIXELS = 20_000_000
GALLERY_IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}

folders = GalleryFolderTable.__table__
folder_items = GalleryFolderItemTable.__table__
gallery_uploads = GalleryUploadTable.__table__
FOLDER_COLUMNS = (folders.c.id, folders.c.name, folders.c.created_at)


class FolderName(BaseModel):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=folders.c.name.type.length,
            pattern=r"^[^\x00]+$",
        ),
    ]


class FolderItem(BaseModel):
    kind: Literal["generated", "recolor", "uploaded"]
    id: UUID


class MoveFolderItems(BaseModel):
    folder_id: UUID | None
    items: list[FolderItem] = Field(max_length=MAX_MOVE_ITEMS)


class TrashItems(BaseModel):
    items: list[FolderItem]


def get_gallery_engine():
    return get_engine()


ITEM_COLUMNS = (
    "id",
    "kind",
    "job_id",
    "sku_id",
    "output_type",
    "platform",
    "file_url",
    "created_at",
    "original_name",
    "machine_status",
    "review_status",
    "is_final",
    "color_name",
    "snapshot",
)


def _items_query(tenant_id, kind: str, query: str, job_id: UUID | None = None):
    assets = AssetTable.__table__
    reviews = AssetReviewTable.__table__
    jobs = JobTable.__table__
    recolor_jobs = RecolorJobTable.__table__
    recolor_versions = RecolorVersionTable.__table__
    pattern = f"%{query}%"

    generated = (
        select(
            assets.c.asset_id.label("id"),
            literal("generated", type_=String()).label("kind"),
            assets.c.job_id.label("job_id"),
            assets.c.sku_id.label("sku_id"),
            assets.c.output_type.label("output_type"),
            assets.c.platform.label("platform"),
            assets.c.file_path.label("file_url"),
            assets.c.created_at.label("created_at"),
            literal(None, type_=String()).label("original_name"),
            assets.c.status.label("machine_status"),
            reviews.c.decision.label("review_status"),
            func.coalesce(reviews.c.final, False).label("is_final"),
            literal(None, type_=String()).label("color_name"),
            literal(None, type_=JSON()).label("snapshot"),
        )
        .select_from(
            assets.join(jobs, jobs.c.job_id == assets.c.job_id).outerjoin(
                reviews, reviews.c.asset_id == assets.c.asset_id
            )
        )
        .where(
            assets.c.tenant_id == tenant_id,
            jobs.c.tenant_id == tenant_id,
            jobs.c.source != "demo",
            or_(
                assets.c.status == AssetStatus.success,
                and_(assets.c.status == AssetStatus.failed, reviews.c.decision == "approved"),
            ),
            assets.c.file_path.is_not(None),
            assets.c.output_type.in_([item.value for item in OutputType]),
        )
    )
    recolor = (
        select(
            recolor_versions.c.id.label("id"),
            literal("recolor", type_=String()).label("kind"),
            recolor_versions.c.job_id.label("job_id"),
            recolor_jobs.c.snapshot["source_sku_id"].as_string().label("sku_id"),
            (
                recolor_versions.c.kind
                + literal(":", type_=String())
                + recolor_versions.c.color_id
                + literal(":", type_=String())
                + recolor_versions.c.slot_id
            ).label("output_type"),
            literal(None, type_=String()).label("platform"),
            recolor_versions.c.file_key.label("file_url"),
            recolor_versions.c.created_at.label("created_at"),
            literal(None, type_=String()).label("original_name"),
            literal(None, type_=String()).label("machine_status"),
            recolor_versions.c.review["decision"].as_string().label("review_status"),
            recolor_versions.c.is_final.label("is_final"),
            literal(None, type_=String()).label("color_name"),
            recolor_jobs.c.snapshot.label("snapshot"),
        )
        .select_from(
            recolor_versions.join(recolor_jobs, recolor_jobs.c.id == recolor_versions.c.job_id)
        )
        .where(
            recolor_jobs.c.tenant_id == tenant_id,
            recolor_versions.c.kind.in_(["image", "trial"]),
            recolor_versions.c.status == "ready",
            recolor_versions.c.file_key.is_not(None),
        )
    )
    uploaded = select(
        gallery_uploads.c.id.label("id"),
        literal("uploaded", type_=String()).label("kind"),
        literal(None, type_=Uuid()).label("job_id"),
        gallery_uploads.c.original_name.label("sku_id"),
        literal("本地导入图片", type_=String()).label("output_type"),
        literal(None, type_=String()).label("platform"),
        gallery_uploads.c.object_key.label("file_url"),
        gallery_uploads.c.created_at.label("created_at"),
        gallery_uploads.c.original_name.label("original_name"),
        literal(None, type_=String()).label("machine_status"),
        literal(None, type_=String()).label("review_status"),
        literal(False).label("is_final"),
        literal(None, type_=String()).label("color_name"),
        literal(None, type_=JSON()).label("snapshot"),
    ).where(
        gallery_uploads.c.tenant_id == tenant_id,
        gallery_uploads.c.original_name.ilike(pattern) if query else literal(True),
    )
    combined = (
        generated
        if kind == "generated"
        else recolor
        if kind == "recolor"
        else uploaded
        if kind == "uploaded"
        else union_all(generated, recolor, uploaded)
    ).subquery()
    query_stmt = select(*(combined.c[name] for name in ITEM_COLUMNS))
    if job_id is not None:
        query_stmt = query_stmt.where(combined.c.job_id == job_id)
    if query:
        query_stmt = query_stmt.where(
            cast(combined.c.sku_id, String).ilike(pattern)
            | cast(combined.c.job_id, String).ilike(pattern)
            | combined.c.output_type.ilike(pattern)
        )
    return query_stmt


def _decorate(row) -> dict:
    result = dict(row)
    result["manual_approved"] = result.get("machine_status") == AssetStatus.failed and result.get("review_status") == "approved"
    platform = result["platform"] or ""
    base_platform, _, variant = platform.partition(":")
    result["template_eligible"] = bool(
        result["kind"] == "generated"
        and not result.get("deleted_at")
        and result["file_url"]
        and base_platform
        and result["output_type"] in GALLERY_TEMPLATE_OUTPUTS
        and (
            variant in DETAIL_VARIANTS
            if result["output_type"] == OutputType.detail_page
            else ":" not in platform
        )
    )
    if result["kind"] == "uploaded":
        result["file_url"] = f"/api/v1/files/{result['file_url']}"
        result["template_eligible"] = False
        result["manual_approved"] = False
        result.pop("snapshot", None)
        return result
    if result["kind"] == "recolor":
        snapshot = result.pop("snapshot")
        version_kind, color_id, slot_id = result["output_type"].split(":", 2)
        color = next((item for item in snapshot["colors"] if item["id"] == color_id), None)
        slot = next((item for item in snapshot["slots"] if item["id"] == slot_id), None)
        result["color_name"] = color["name"] if color else None
        label = "复色试色" if version_kind == "trial" else "复色生成"
        result["output_type"] = f"{label} · {slot['name']}"
        result["file_url"] = f"/api/v1/files/{result['file_url']}"
    else:
        result.pop("snapshot", None)
    return result


def _inspect_gallery_image(data: bytes) -> str:
    with Image.open(BytesIO(data), formats=list(GALLERY_IMAGE_FORMATS)) as image:
        image_format = image.format
        if (
            image_format not in GALLERY_IMAGE_FORMATS
            or image.width < 1 or image.height < 1
            or image.width * image.height > MAX_GALLERY_UPLOAD_PIXELS
            or getattr(image, "n_frames", 1) != 1
        ):
            raise ValueError("Unsupported image")
        image.verify()
    with Image.open(BytesIO(data), formats=list(GALLERY_IMAGE_FORMATS)) as image:
        image.load()
    return GALLERY_IMAGE_FORMATS[image_format]


@router.post("/uploads", status_code=201)
async def upload_gallery_image(
    tenant: TenantDep,
    file: UploadFile = File(...),
    folder_name: Annotated[str, Form(min_length=1, max_length=80)] = "",
    engine=Depends(get_gallery_engine),
):
    try:
        clean_folder_name = FolderName(name=folder_name).name
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="请输入有效的文件夹名称") from exc
    try:
        data = await file.read(MAX_GALLERY_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    if not data or len(data) > MAX_GALLERY_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="图片必须大于 0 且不超过 15 MiB")
    try:
        extension = await asyncio.to_thread(_inspect_gallery_image, data)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(
            status_code=422, detail="请上传有效的静态 JPG、PNG 或 WebP 图片（最大 2000 万像素）",
        ) from exc

    original_name = PurePosixPath((file.filename or "图片").replace("\\", "/")).name
    original_name = "".join(char for char in original_name if char >= " " and char != "\x7f")[:255]
    original_name = original_name or "图片"
    tenant_id = tenant.tenant_id
    async with engine.begin() as connection:
        await _lock_workspace_gallery_writes(connection, tenant_id)
        folder_insert = _gallery_insert(connection, folders).values(
            id=uuid4(), tenant_id=tenant_id, name=clean_folder_name, created_at=datetime.now(UTC),
        ).on_conflict_do_nothing(index_elements=[folders.c.tenant_id, folders.c.name])
        folder_id = await connection.scalar(folder_insert.returning(folders.c.id))
        if folder_id is None:
            folder_id = await connection.scalar(
                select(folders.c.id).where(
                    folders.c.tenant_id == tenant_id, folders.c.name == clean_folder_name,
                )
            )

    upload_id = uuid4()
    object_key = f"gallery/uploads/{tenant_id}/{upload_id.hex}.{extension}"
    try:
        file_url = await get_storage().save_gallery_upload(
            str(tenant_id), upload_id.hex, data, extension,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail="无法保存图库图片，请重试") from exc

    created_at = datetime.now(UTC)
    async with engine.begin() as connection:
        await connection.execute(gallery_uploads.insert().values(
            id=upload_id, tenant_id=tenant_id, object_key=object_key,
            original_name=original_name, created_at=created_at,
        ))
        await connection.execute(folder_items.insert().values(
            tenant_id=tenant_id, kind="uploaded", image_id=upload_id, folder_id=folder_id,
        ))
    return {
        "id": str(upload_id), "kind": "uploaded", "original_name": original_name,
        "file_url": file_url, "folder_id": str(folder_id), "created_at": created_at,
    }


@router.get("")
async def list_gallery(
    tenant: TenantDep,
    response: Response,
    engine=Depends(get_gallery_engine),
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=MAX_PAGE_SIZE),
    q: str = Query("", max_length=120),
    kind: Literal["all", "generated", "recolor", "uploaded"] = "all",
    folder: FolderFilter = "all",
    job_id: UUID | None = None,
):
    items = _items_query(tenant.tenant_id, kind, q.strip(), job_id).subquery()
    filed_items = items.outerjoin(
        folder_items,
        and_(
            folder_items.c.tenant_id == tenant.tenant_id,
            folder_items.c.kind == items.c.kind,
            folder_items.c.image_id == items.c.id,
        ),
    )
    if folder == "trash":
        query = select(items, folder_items.c.folder_id, trash_items.c.deleted_at).select_from(
            filed_items.join(trash_items, trash_key(tenant.tenant_id, items.c.kind, items.c.id))
        )
    else:
        query = select(items, folder_items.c.folder_id).select_from(filed_items).where(
            ~is_trashed(tenant.tenant_id, items.c.kind, items.c.id)
        )
        if folder == "unfiled":
            query = query.where(folder_items.c.folder_id.is_(None))
        elif isinstance(folder, UUID):
            query = query.where(folder_items.c.folder_id == folder)
    query = (
        query.order_by(items.c.created_at.desc().nulls_last(), items.c.kind, items.c.id)
        .offset(offset)
        .limit(limit + 1)
    )
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": [_decorate(row) for row in rows[:limit]], "has_more": len(rows) > limit}


def _owned_folder(tenant_id: UUID, folder_id: UUID):
    return and_(folders.c.tenant_id == tenant_id, folders.c.id == folder_id)


async def _lock_folder(connection: AsyncConnection, tenant_id: UUID, folder_id: UUID) -> None:
    query = select(folders.c.id).where(_owned_folder(tenant_id, folder_id)).with_for_update()
    if (await connection.execute(query)).scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Gallery folder not found")


def _gallery_insert(connection: AsyncConnection, table):
    return (sqlite_insert if connection.dialect.name == "sqlite" else postgres_insert)(table)


async def _lock_workspace_gallery_writes(connection: AsyncConnection, tenant_id: UUID) -> None:
    if connection.dialect.name == "sqlite":
        await connection.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        tenants = TenantTable.__table__
        await connection.execute(
            select(tenants.c.tenant_id)
            .where(tenants.c.tenant_id == tenant_id)
            .with_for_update(key_share=True)
        )


async def _validate_visible_items(
    connection: AsyncConnection,
    tenant_id: UUID,
    keys: list[tuple[str, UUID]],
    *,
    active_only: bool,
) -> None:
    items = _items_query(tenant_id, "all", "").subquery()
    query = select(items.c.kind, items.c.id).where(tuple_(items.c.kind, items.c.id).in_(keys))
    if active_only:
        query = query.where(~is_trashed(tenant_id, items.c.kind, items.c.id))
    if len(set((await connection.execute(query)).all())) != len(keys):
        raise HTTPException(status_code=404, detail="Gallery item not found")


@router.get("/folders")
async def list_folders(tenant: TenantDep, engine=Depends(get_gallery_engine)):
    query = (
        select(*FOLDER_COLUMNS)
        .where(folders.c.tenant_id == tenant.tenant_id)
        .order_by(folders.c.name, folders.c.id)
    )
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()
    return {"folders": [dict(row) for row in rows]}


@router.post("/folders", status_code=201)
async def create_folder(payload: FolderName, tenant: TenantDep, engine=Depends(get_gallery_engine)):
    async with engine.begin() as connection:
        query = (
            _gallery_insert(connection, folders)
            .values(
                id=uuid4(),
                tenant_id=tenant.tenant_id,
                name=payload.name,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=[folders.c.tenant_id, folders.c.name])
            .returning(*FOLDER_COLUMNS)
        )
        row = (await connection.execute(query)).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=409, detail="Gallery folder name already exists")
    return dict(row)


@router.put("/folders/items")
async def move_folder_items(
    payload: MoveFolderItems, tenant: TenantDep, engine=Depends(get_gallery_engine)
):
    tenant_id = tenant.tenant_id
    folder_id = payload.folder_id
    keys = sorted({(item.kind, item.id) for item in payload.items})
    async with engine.begin() as connection:
        await _lock_workspace_gallery_writes(connection, tenant_id)
        if folder_id is not None:
            await _lock_folder(connection, tenant_id, folder_id)
        if not keys:
            return {"moved": 0}

        await _validate_visible_items(connection, tenant_id, keys, active_only=True)

        if folder_id is None:
            query = folder_items.delete().where(
                folder_items.c.tenant_id == tenant_id,
                tuple_(folder_items.c.kind, folder_items.c.image_id).in_(keys),
            )
        else:
            insert = _gallery_insert(connection, folder_items).values(
                [
                    {
                        "tenant_id": tenant_id,
                        "kind": kind,
                        "image_id": image_id,
                        "folder_id": folder_id,
                    }
                    for kind, image_id in keys
                ]
            )
            query = insert.on_conflict_do_update(
                index_elements=[
                    folder_items.c.tenant_id,
                    folder_items.c.kind,
                    folder_items.c.image_id,
                ],
                set_={"folder_id": insert.excluded.folder_id},
                where=folder_items.c.folder_id != insert.excluded.folder_id,
            )
        changed = await connection.scalars(query.returning(folder_items.c.image_id))
        moved = len(changed.all())
    return {"moved": moved}


async def _change_trash(
    payload: TrashItems, tenant_id: UUID, engine: AsyncEngine, *, restore: bool
) -> dict[str, int]:
    keys = sorted({(item.kind, item.id) for item in payload.items})
    if len(keys) > MAX_TRASH_ITEMS:
        raise HTTPException(
            status_code=422, detail=f"Select at most {MAX_TRASH_ITEMS} gallery items"
        )
    if not keys:
        return {"changed": 0}

    async with engine.begin() as connection:
        await _lock_workspace_gallery_writes(connection, tenant_id)
        await _validate_visible_items(connection, tenant_id, keys, active_only=False)
        if restore:
            query = trash_items.delete().where(
                trash_items.c.tenant_id == tenant_id,
                tuple_(trash_items.c.kind, trash_items.c.image_id).in_(keys),
            )
        else:
            deleted_at = datetime.now(UTC)
            query = (
                _gallery_insert(connection, trash_items)
                .values(
                    [
                        {
                            "tenant_id": tenant_id,
                            "kind": kind,
                            "image_id": image_id,
                            "deleted_at": deleted_at,
                        }
                        for kind, image_id in keys
                    ]
                )
                .on_conflict_do_nothing(index_elements=list(trash_items.primary_key.columns))
            )
        changed = len((await connection.scalars(query.returning(trash_items.c.image_id))).all())
    return {"changed": changed}


@router.put("/trash")
async def trash_gallery_items(
    payload: TrashItems, tenant: TenantDep, engine=Depends(get_gallery_engine)
):
    return await _change_trash(payload, tenant.tenant_id, engine, restore=False)


@router.put("/trash/restore")
async def restore_gallery_items(
    payload: TrashItems, tenant: TenantDep, engine=Depends(get_gallery_engine)
):
    return await _change_trash(payload, tenant.tenant_id, engine, restore=True)


@router.patch("/folders/{folder_id}")
async def rename_folder(
    folder_id: UUID, payload: FolderName, tenant: TenantDep, engine=Depends(get_gallery_engine)
):
    query = (
        folders.update()
        .where(_owned_folder(tenant.tenant_id, folder_id))
        .values(name=payload.name)
        .returning(*FOLDER_COLUMNS)
    )
    try:
        async with engine.begin() as connection:
            row = (await connection.execute(query)).mappings().one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="文件夹不存在或不可访问")
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Gallery folder name already exists") from exc
    return dict(row)


@router.delete("/folders/{folder_id}", status_code=204)
async def delete_folder(folder_id: UUID, tenant: TenantDep, engine=Depends(get_gallery_engine)):
    tenant_id = tenant.tenant_id
    style_jobs = StyleUnifyJobTable.__table__
    async with engine.begin() as connection:
        await _lock_folder(connection, tenant_id, folder_id)
        await connection.execute(
            folder_items.delete().where(
                folder_items.c.tenant_id == tenant_id, folder_items.c.folder_id == folder_id
            )
        )
        in_folder = (style_jobs.c.tenant_id == tenant_id, style_jobs.c.gallery_folder_id == folder_id)
        await connection.execute(
            select(style_jobs.c.id).where(*in_folder).order_by(style_jobs.c.id).with_for_update()
        )
        await connection.execute(style_jobs.update().where(*in_folder).values(gallery_folder_id=None))
        await connection.execute(folders.delete().where(_owned_folder(tenant_id, folder_id)))
    return Response(status_code=204)


@router.get("/jobs/{job_id}")
async def gallery_job_assets(
    job_id: UUID,
    tenant: TenantDep,
    engine=Depends(get_gallery_engine),
    sku_id: str = Query(..., min_length=1, max_length=255),
):
    assets = AssetTable.__table__
    jobs = JobTable.__table__
    reviews = AssetReviewTable.__table__
    async with engine.connect() as connection:
        rows = (
            (
                await connection.execute(
                    select(
                        assets.c.asset_id.label("id"),
                        literal("generated", type_=String()).label("kind"),
                        assets.c.job_id.label("job_id"),
                        assets.c.sku_id.label("sku_id"),
                        assets.c.output_type.label("output_type"),
                        assets.c.platform.label("platform"),
                        assets.c.file_path.label("file_url"),
                        assets.c.created_at.label("created_at"),
                        reviews.c.decision.label("review_status"),
                        func.coalesce(reviews.c.final, False).label("is_final"),
                        literal(None, type_=String()).label("color_name"),
                    )
                    .select_from(
                        assets.join(jobs, jobs.c.job_id == assets.c.job_id).outerjoin(
                            reviews, reviews.c.asset_id == assets.c.asset_id
                        )
                    )
                    .where(
                        assets.c.tenant_id == tenant.tenant_id,
                        jobs.c.tenant_id == tenant.tenant_id,
                        jobs.c.job_id == job_id,
                        jobs.c.source != "demo",
                        assets.c.sku_id == sku_id,
                        assets.c.status == AssetStatus.success,
                        assets.c.file_path.is_not(None),
                        assets.c.output_type.in_([item.value for item in OutputType]),
                        ~is_trashed(tenant.tenant_id, "generated", assets.c.asset_id),
                    )
                    .order_by(assets.c.created_at, assets.c.asset_id)
                )
            )
            .mappings()
            .all()
        )
    return {
        "items": [
            {
                **dict(row),
            }
            for row in rows
        ]
    }

import csv
import base64
import binascii
import io
import json
from pathlib import Path
from uuid import UUID, uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from loguru import logger
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from mediaforge.config import get_settings
from mediaforge.db import product_import_store as imports
from mediaforge.db.engine import get_engine
from mediaforge.db.product_store import build_product_record, normalize_product_fields
from mediaforge.db.tables import ProductImportBatchTable, ProductImportRowTable, ProductTable, TenantTable
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.gateway.middleware.rate_limit import limiter
from mediaforge.models.amazon_image_reference import amazon_image_url
from mediaforge.models.tenant import Tenant
from mediaforge.rag.amazon_product_import import preview_amazon_gallery, preview_amazon_import
from mediaforge.rag.amazon_research import AmazonFetchError, AmazonSourceError
from mediaforge.rag.embeddings import DashScopeEmbeddingClient
from mediaforge.rag.factory import get_vector_store
from mediaforge.rag.models import RagResult
from mediaforge.rag.product_share import MAX_GALLERY_IMAGES, ProductShareError, preview_product_share
from mediaforge.storage import get_storage

router = APIRouter(prefix="/api/v1/rag")

REQUIRED_COLS = {"product_id", "category", "style", "color"}
ALLOWED_CONTENT_TYPES = {
    "text/csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/octet-stream",
}


class IngestResponse(BaseModel):
    accepted: int
    message: str
    batch_id: UUID | None = None


class IngestFieldChange(BaseModel):
    field: str
    previous: str | None
    replacement: str | None


class IngestOverwrite(BaseModel):
    fields: list[IngestFieldChange]
    existing_cover: bool
    existing_gallery_count: int


class IngestPreviewRow(BaseModel):
    row_number: int
    product_id: str
    image_ref: str
    has_image_url: bool
    image_name: str
    existing: bool = False
    overwrite: IngestOverwrite | None = None


class IngestIssue(BaseModel):
    row_number: int
    product_id: str
    reason: str


class IngestPreviewResponse(BaseModel):
    rows: list[IngestPreviewRow]
    skipped: int
    issues: list[IngestIssue]
    total: int
    upload_limit: int


_MAX_IMPORT_BYTES = 128 * 1024 * 1024
_MAX_SINGLE_IMAGE_BYTES = 15 * 1024 * 1024
_SINGLE_IMAGE_TYPES = {
    "image/jpeg": ("JPEG", ".jpg"),
    "image/png": ("PNG", ".png"),
    "image/webp": ("WEBP", ".webp"),
}


class ProductLinkRequest(BaseModel):
    text: str = Field(min_length=1, max_length=16_000)


class ProductLinkPreview(BaseModel):
    product_id: str
    title: str
    image_data: str
    gallery_image_data: list[str] = Field(default_factory=list)


class AmazonImportLink(BaseModel):
    url: str = Field(min_length=1, max_length=2000)


class AmazonImportProduct(BaseModel):
    asin: str = Field(pattern=r"^[A-Z0-9]{10}$")
    title: str = Field(min_length=1, max_length=500)
    images: list[str] = Field(min_length=1, max_length=MAX_GALLERY_IMAGES)

    @field_validator("images")
    @classmethod
    def validate_images(cls, images: list[str]) -> list[str]:
        urls = []
        for value in images:
            if not (url := amazon_image_url(value)):
                raise ValueError("仅可导入 Amazon 商品图片")
            urls.append(url)
        if len(set(urls)) != len(urls):
            raise ValueError("同一商品不能重复选择同一张图片")
        return urls


class AmazonImportSelection(BaseModel):
    products: list[AmazonImportProduct] = Field(min_length=1, max_length=100)


class IngestStatusResponse(BaseModel):
    status: str
    count: int
    backend: str


class SearchRequest(BaseModel):
    query: str
    category: str = ""
    image_url: str = ""
    top_k: int = 5


class SearchResult(BaseModel):
    product_id: str
    score: float
    image_url: str
    metadata: dict


class SearchResponse(BaseModel):
    results: list[SearchResult]


def _parse_csv(content: bytes) -> list[dict]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("gb18030")
    reader = csv.DictReader(io.StringIO(text))
    reader.fieldnames = [header.strip() for header in (reader.fieldnames or [])]
    _check_headers(reader.fieldnames)
    result = []
    while True:
        row_number = reader.line_num + 1
        row = next(reader, None)
        if row is None:
            return result
        result.append({**row, "_row_number": row_number})


def _parse_excel(content: bytes) -> list[dict]:
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        rows = wb.active.iter_rows(values_only=True)
        headers = [str(cell or "").strip() for cell in next(rows, ())]
        _check_headers(headers)
        return [
            {**dict(zip(headers, row)), "_row_number": row_number}
            for row_number, row in enumerate(rows, start=2) if any(cell is not None for cell in row)
        ]
    finally:
        wb.close()


def _check_headers(headers: list[str]) -> None:
    if not headers:
        raise ValueError("表格是空的，请使用导入模板填写商品。")
    missing = REQUIRED_COLS - set(headers)
    if missing:
        raise ValueError(f"表格缺少必填列：{', '.join(sorted(missing))}")


def _rows_to_items(rows: list[dict]) -> tuple[list[dict], list[IngestIssue]]:
    seen: dict[str, int] = {}
    clean: list[dict] = []
    issues = []
    for row in rows:
        value = row.get("product_id")
        pid = str(value).strip() if value is not None else ""
        row_number = row["_row_number"]
        if not pid or pid in seen or len(pid) > 210:
            reason = f"SKU 重复，保留第 {seen[pid]} 行" if pid in seen else (
                "SKU 超过 210 个字符" if pid else "SKU 为空"
            )
            issues.append(IngestIssue(row_number=row_number, product_id=pid, reason=reason))
        else:
            seen[pid] = row_number
            try:
                normalize_product_fields(row)
            except (TypeError, ValueError, OverflowError):
                issues.append(IngestIssue(row_number=row_number, product_id=pid, reason="销量必须填写整数"))
                continue
            clean.append({**row, "product_id": pid})
    return clean, issues


async def _read_catalog(file: UploadFile) -> tuple[list[dict], list[IngestIssue]]:
    filename = (file.filename or "").lower()
    ct = (file.content_type or "").split(";")[0].strip().lower()
    if filename.endswith(".xls"):
        raise HTTPException(415, "旧版 .xls 请先另存为 .xlsx 或 CSV 后再导入。")
    if not filename.endswith((".xlsx", ".csv")) and ct not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, "请选择 .xlsx 或 .csv 表格。")
    is_excel = filename.endswith(".xlsx") or (
        not filename.endswith(".csv") and ct == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    limit = get_settings().max_upload_size
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, "表格超过上传大小限制。")
    try:
        parsed = await run_in_threadpool(_parse_excel if is_excel else _parse_csv, content)
    except (UnicodeDecodeError, csv.Error, BadZipFile, InvalidFileException, ParseError, KeyError, OSError) as exc:
        raise HTTPException(422, "无法读取表格，请检查文件格式，或用 Excel 另存为 .xlsx 后重试。") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _rows_to_items(parsed)


def _image_filename(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1]


def _image_reference(row: dict) -> IngestPreviewRow:
    ref = str(row.get("image_url") or row.get("image_path") or "").strip()
    has_image_url = ref.startswith(("http://", "https://", "data:"))
    return IngestPreviewRow(
        row_number=row["_row_number"],
        product_id=row["product_id"],
        image_ref="表格内嵌图片" if ref.startswith("data:") else ref,
        has_image_url=has_image_url,
        image_name="" if has_image_url else _image_filename(ref).lower(),
    )


@router.post("/ingest/preview", response_model=IngestPreviewResponse)
@limiter.limit("30/minute")
async def preview_products(
    request: Request,
    file: UploadFile = File(...),
    tenant: Tenant = Depends(get_tenant_only),
) -> IngestPreviewResponse:
    rows, issues = await _read_catalog(file)
    existing = await _existing_products(tenant, [row["product_id"] for row in rows])
    preview = []
    for row in rows:
        item = _image_reference(row)
        previous = existing.get(item.product_id)
        if previous is not None:
            item.existing = True
            item.overwrite = IngestOverwrite(
                fields=[
                    IngestFieldChange(
                        field=field,
                        previous=None if previous[field] is None else str(previous[field]),
                        replacement=None if value is None else str(value),
                    )
                    for field, value in normalize_product_fields(row).items() if previous[field] != value
                ],
                existing_cover=bool(previous["image_url"]),
                existing_gallery_count=len(previous["gallery_image_urls"] or []),
            )
        preview.append(item)
    return IngestPreviewResponse(
        rows=preview, skipped=len(issues), issues=issues,
        total=len(rows) + len(issues), upload_limit=_MAX_IMPORT_BYTES,
    )


async def _existing_products(tenant: Tenant, skus: list[str]) -> dict[str, dict]:
    if not skus:
        return {}
    table = ProductTable.__table__
    fields = [table.c[name] for name in normalize_product_fields({})]
    existing = {}
    async with get_engine().connect() as conn:
        for start in range(0, len(skus), 1000):
            document_ids = [f"{tenant.tenant_id}:{sku}" for sku in skus[start:start + 1000]]
            result = await conn.execute(
                select(table.c.sku_code, table.c.image_url, table.c.gallery_image_urls, *fields).where(
                    table.c.tenant_id == tenant.tenant_id,
                    table.c.visibility == "private",
                    table.c.document_id.in_(document_ids),
                )
            )
            existing.update((row["sku_code"], dict(row)) for row in result.mappings())
    return existing


@router.post("/ingest/link/preview", response_model=ProductLinkPreview)
@limiter.limit("15/minute")
async def preview_product_link(
    request: Request,
    body: ProductLinkRequest,
    tenant: Tenant = Depends(get_tenant_only),
) -> ProductLinkPreview:
    try:
        return ProductLinkPreview(**await preview_product_share(body.text))
    except ProductShareError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/ingest/amazon/preview")
@limiter.limit("15/minute")
async def preview_amazon_products(
    request: Request,
    body: AmazonImportLink,
    tenant: Tenant = Depends(get_tenant_only),
):
    try:
        return await preview_amazon_import(body.url)
    except (AmazonSourceError, AmazonFetchError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/ingest/amazon/gallery")
@limiter.limit("30/minute")
async def preview_amazon_product_gallery(
    request: Request,
    body: AmazonImportLink,
    tenant: Tenant = Depends(get_tenant_only),
):
    try:
        return await preview_amazon_gallery(body.url)
    except (AmazonSourceError, AmazonFetchError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/ingest/amazon", response_model=IngestResponse)
@limiter.limit("5/minute")
async def ingest_amazon_products(
    request: Request,
    body: AmazonImportSelection,
    tenant: Tenant = Depends(get_tenant_only),
) -> IngestResponse:
    if len({product.asin for product in body.products}) != len(body.products):
        raise HTTPException(422, "同一商品不能重复导入。")
    rows = [
        {
            "product_id": f"AMAZON-{product.asin}",
            "description": f"{product.title.strip()}\nhttps://www.amazon.com/dp/{product.asin}",
            "_row_number": index,
            "_amazon_photos": product.images,
        }
        for index, product in enumerate(body.products, 1)
    ]
    batch_id = uuid4()
    await imports.create_batch(batch_id, tenant.tenant_id, rows)
    return IngestResponse(accepted=len(rows), batch_id=batch_id, message="已接收，正在后台导入选中的图片。")


def _read_single_image(content: bytes, content_type: str, limit: int) -> tuple[bytes, str]:
    if content_type not in _SINGLE_IMAGE_TYPES:
        raise HTTPException(415, "请选择 JPG、PNG 或 WebP 图片。")
    if len(content) > limit:
        raise HTTPException(413, "图片超过上传大小限制。")
    image_format, extension = _SINGLE_IMAGE_TYPES[content_type]
    try:
        with Image.open(io.BytesIO(content), formats=(image_format,)) as photo:
            if photo.width * photo.height > 20_000_000 or getattr(photo, "n_frames", 1) != 1:
                raise ValueError("Unsupported image dimensions or frame count")
            photo.load()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "无法读取图片，请重新选择 JPG、PNG 或 WebP 图片。") from exc
    return content, extension


@router.post("/ingest/image", response_model=IngestResponse, status_code=202)
@limiter.limit("5/minute")
async def ingest_single_image(
    request: Request,
    sku: str = Form(...),
    name: str = Form(...),
    image: UploadFile = File(...),
    category: str = Form("服装"),
    tenant: Tenant = Depends(get_tenant_only),
) -> IngestResponse:
    sku, name, category = sku.strip(), name.strip(), category.strip() or "服装"
    if not 1 <= len(sku) <= 64 or sku in {".", ".."} or any(
        char in "/\\%?#" or ord(char) < 32 or ord(char) == 127 for char in sku
    ):
        raise HTTPException(422, "请输入 1–64 个字符的 SKU，不可包含 /、\\、%、?、# 或控制字符。")
    if not 1 <= len(name) <= 160 or "\x00" in name:
        raise HTTPException(422, "请输入 1–160 个字符的商品名称。")
    if len(category) > 64 or "\x00" in category:
        raise HTTPException(422, "品类不可超过 64 个字符。")

    limit = min(_MAX_SINGLE_IMAGE_BYTES, get_settings().max_upload_size)
    try:
        photo = await run_in_threadpool(
            _read_single_image, await image.read(limit + 1), image.content_type or "", limit,
        )
    finally:
        await image.close()
    tenant_id = tenant.tenant_id
    batch_id = uuid4()
    row = {"product_id": sku, "category": category, "description": name, "image_path": "cover", "_row_number": 1}
    product = build_product_record(
        row, document_id=f"{tenant_id}:{sku}", tenant_id=str(tenant_id),
        visibility="private", source_type="user_upload", search_text=f"{category} {name}",
    )
    products = ProductTable.__table__
    batches = ProductImportBatchTable.__table__
    rows = ProductImportRowTable.__table__
    async with get_engine().begin() as conn:
        await conn.scalar(select(TenantTable.tenant_id).where(TenantTable.tenant_id == tenant_id).with_for_update())
        queued = await conn.scalar(select(batches.c.id).join(rows).where(
            batches.c.tenant_id == tenant_id, rows.c.sku == sku, rows.c.status.in_(("pending", "running")),
        ).limit(1))
        if queued is not None:
            raise HTTPException(409, "此 SKU 正在导入，未覆盖任何商品。请查看导入记录或更换 SKU。")
        reserved = await conn.scalar(
            insert(products).values(**product, display_title=name)
            .on_conflict_do_nothing(index_elements=[products.c.document_id])
            .returning(products.c.document_id)
        )
        if reserved is None:
            raise HTTPException(409, "企业商品库已存在此 SKU，未覆盖原商品。请更换 SKU。")
        await _stage_product_rows(batch_id, tenant_id, [row], {"cover": photo})
        await conn.execute(batches.insert().values(id=batch_id, tenant_id=tenant_id))
        await conn.execute(rows.insert().values(
            batch_id=batch_id, sku=sku, row_number=1, inputs=row, stored_images={}, status="pending",
        ))
    return IngestResponse(accepted=1, batch_id=batch_id, message="已接收，正在后台导入图片。")


async def _embed_and_upsert(
    rows: list[dict],
    tenant_id: str,
    image_files: dict[str, tuple[bytes, str]],
) -> None:
    from mediaforge.rag.ingest import embed_and_upsert

    await embed_and_upsert(
        rows,
        image_files=image_files,
        tenant_id=tenant_id,
        visibility="private",
        source_type="user_upload",
        require_image=True,
    )


@router.post("/ingest", response_model=IngestResponse)
@limiter.limit("5/minute")
async def ingest_products(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    images: list[UploadFile] = File(default=[]),
    image_assignments: str = Form(default="{}"),
    only_valid: bool = Form(default=False),
    included_skus: str = Form(default=""),
    track_import: bool = Form(default=False),
    tenant: Tenant = Depends(get_tenant_only),
) -> IngestResponse:
    rows, _ = await _read_catalog(file)
    if included_skus:
        try:
            selected = json.loads(included_skus)
            if not isinstance(selected, list) or not all(isinstance(item, str) for item in selected):
                raise ValueError
        except ValueError as exc:
            raise HTTPException(422, "商品范围格式不正确。") from exc
        selected_skus = set(selected)
        rows = [row for row in rows if row["product_id"] in selected_skus]
        if len(rows) != len(selected_skus):
            raise HTTPException(422, "表格与预览不一致，请重新预览。")
    if not rows:
        raise HTTPException(422, "表格里没有填写 SKU（product_id）的商品。")
    try:
        assignments = json.loads(image_assignments)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, "图片分配数据格式不正确。") from exc
    if not isinstance(assignments, dict):
        raise HTTPException(422, "图片分配数据格式不正确。")
    for sku, assignment in assignments.items():
        names = assignment if isinstance(assignment, list) else [assignment]
        if not 1 <= len(names) <= MAX_GALLERY_IMAGES or any(
            not isinstance(name, str) or not name for name in names
        ):
            raise HTTPException(422, "商品图片分配格式错误，单个商品最多导入 10 张图。")
        names = [name.lower() for name in names]
        if len(set(names)) != len(names):
            raise HTTPException(422, "同一商品的图片文件名不能重复。")
        assignments[sku] = names

    image_files: dict[str, tuple[bytes, str]] = {}
    limit = get_settings().max_upload_size
    total_bytes = 0
    for image in images:
        try:
            filename = _image_filename(image.filename or "")
            if not filename:
                continue
            image_content = await image.read(limit + 1)
            if len(image_content) > limit:
                raise HTTPException(413, "图片超过上传大小限制。")
            total_bytes += len(image_content)
            if total_bytes > _MAX_IMPORT_BYTES:
                raise HTTPException(413, "本批图片超过 128 MB，请分批提交。")
            ext = Path(filename).suffix or ".jpg"
            image_files[filename.lower()] = (image_content, ext)
        finally:
            await image.close()

    missing_images: list[str] = []
    valid_rows: list[dict] = []
    for row in rows:
        reference = _image_reference(row)
        assigned = assignments.get(reference.product_id)
        if assigned is None and reference.has_image_url:
            valid_rows.append(row)
            continue
        names = assigned if assigned is not None else [reference.image_name]
        missing = [name for name in names if name not in image_files]
        if not missing:
            valid_rows.append(row)
            row.update(image_url="", image_path=names[0])
            if len(names) > 1:
                row["gallery_image_paths"] = names[1:]
        else:
            label = "、".join(missing) or reference.image_ref or "未填写图片文件名"
            missing_images.append(f"{reference.product_id}（{label}）")
    if missing_images and (not only_valid or not valid_rows):
        preview = "；".join(missing_images[:10])
        suffix = f"；另有 {len(missing_images) - 10} 条" if len(missing_images) > 10 else ""
        raise HTTPException(
            status_code=422,
            detail=f"以下商品没有匹配到上传图片：{preview}{suffix}",
        )

    batch_id = None
    if track_import:
        batch_id = uuid4()
        await _stage_product_rows(batch_id, tenant.tenant_id, valid_rows, image_files)
        await imports.create_batch(batch_id, tenant.tenant_id, jsonable_encoder(valid_rows))
    else:
        background_tasks.add_task(_embed_and_upsert, valid_rows, str(tenant.tenant_id), image_files)

    return IngestResponse(
        accepted=len(valid_rows),
        batch_id=batch_id,
        message=f"Accepted {len(valid_rows)} products. Embedding and indexing in background.",
    )


async def _stage_product_rows(
    batch_id: UUID, tenant_id: UUID, rows: list[dict], images: dict[str, tuple[bytes, str]],
) -> None:
    storage = get_storage()
    staged: dict[str, dict[str, str]] = {}

    async def store_photo(content: bytes, ext: str) -> dict[str, str]:
        key = f"internal/product-imports/{tenant_id}/{batch_id}/{uuid4()}"
        try:
            await storage.put_internal(key, content)
        except Exception as exc:
            raise HTTPException(503, "商品照片暂存失败，请检查存图服务后重新提交。") from exc
        return {"key": key, "ext": ext}

    for row in rows:
        files = []
        gallery = row.get("gallery_image_paths")
        names = [str(row.get("image_path") or ""), *(gallery if isinstance(gallery, list) else [])]
        if not row.get("image_url"):
            for name in names:
                if name not in staged:
                    staged[name] = await store_photo(*images[name])
                files.append(staged[name])
        elif str(row["image_url"]).startswith("data:"):
            header, _, encoded = row["image_url"].partition(",")
            allowed = {"data:image/jpeg;base64": ".jpg", "data:image/png;base64": ".png",
                       "data:image/webp;base64": ".webp", "data:image/gif;base64": ".gif"}
            try:
                if header not in allowed:
                    raise ValueError
                files.append(await store_photo(base64.b64decode(encoded, validate=True), allowed[header]))
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(422, "表格内嵌图片格式无法读取") from exc
            row["image_url"] = ""
        row["_staged_photos"] = files


@router.get("/imports")
async def list_product_imports(
    offset: int = Query(0, ge=0, le=10000),
    tenant: Tenant = Depends(get_tenant_only),
):
    return await imports.list_batches(tenant.tenant_id, offset)


@router.get("/imports/{batch_id}")
async def get_product_import(
    batch_id: UUID,
    offset: int = Query(0, ge=0, le=10000),
    tenant: Tenant = Depends(get_tenant_only),
):
    result = await imports.get_batch(tenant.tenant_id, batch_id, offset)
    if result is None:
        raise HTTPException(404, "导入批次不存在或无法访问")
    return result


class ProductImportRetry(BaseModel):
    sku: str = Field(min_length=1, max_length=255)


@router.post("/imports/{batch_id}/retry", status_code=202)
async def retry_product_import_row(
    batch_id: UUID, body: ProductImportRetry,
    tenant: Tenant = Depends(get_tenant_only),
):
    if not await imports.retry_row(tenant.tenant_id, batch_id, body.sku):
        raise HTTPException(409, "此行不可重试，请刷新导入状态")
    return {"status": "pending"}


@router.get("/status", response_model=IngestStatusResponse)
async def ingest_status(
    tenant: Tenant = Depends(get_tenant_only),
) -> IngestStatusResponse:
    vector_store = get_vector_store()
    health = await vector_store.health()
    return IngestStatusResponse(
        status=health.get("status", "unknown"),
        count=health.get("count", 0),
        backend=health.get("backend", "unknown"),
    )


@router.post("/search", response_model=SearchResponse)
async def search_products(
    body: SearchRequest,
    tenant: Tenant = Depends(get_tenant_only),
) -> SearchResponse:
    from mediaforge.rag.cached_retriever import CachedRetriever
    from mediaforge.rag.retriever import ReferenceRetriever

    embed_client = DashScopeEmbeddingClient()

    query_dense = None
    query_image = None

    try:
        query_dense = await embed_client.embed_text(body.query)
    except Exception as exc:
        logger.warning("Text dense embedding failed; BM25 search remains available: {}", exc)

    if body.image_url:
        try:
            query_image = await embed_client.embed_image(body.image_url)
        except Exception as exc:
            logger.warning("Embedding image failed: {}", exc)

    vector_store = get_vector_store()
    from mediaforge.db.redis_client import get_redis

    redis = await get_redis()
    cached = CachedRetriever(vector_store, redis=redis)
    retriever = ReferenceRetriever(cached)

    refs = await retriever.retrieve(
        image_path=body.image_url or None,
        text=body.query,
        category=body.category,
        tenant_id=str(tenant.tenant_id),
        top_k=body.top_k,
        query_dense=query_dense,
        query_image=query_image,
    )

    # Optional rerank
    if refs and len(refs) > 1:
        candidates = [
            {**r.metadata, "product_id": r.product_id, "image_url": r.image_url, "score": r.score}
            for r in refs
        ]
        try:
            reranked = await embed_client.rerank(
                query_text=body.query,
                query_image_path=body.image_url or None,
                candidates=candidates,
                top_n=body.top_k,
            )
            refs = [
                RagResult(
                    product_id=c["product_id"],
                    score=c.get("rerank_score", c.get("score", 0.0)),
                    image_url=c.get("image_url", ""),
                    metadata={
                        k: v
                        for k, v in c.items()
                        if k not in {"product_id", "image_url", "score", "rerank_score"}
                    },
                )
                for c in reranked
            ]
        except Exception as exc:
            logger.warning("Rerank failed: {}", exc)

    return SearchResponse(
        results=[
            SearchResult(
                product_id=r.product_id,
                score=r.score,
                image_url=r.image_url,
                metadata=r.metadata,
            )
            for r in refs
        ]
    )

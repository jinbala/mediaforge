import asyncio
import re
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from json import dumps
from struct import error as StructError
from typing import TypedDict
from uuid import UUID, uuid4

from aiohttp import ClientError as HttpClientError
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from mediaforge.auth.tenant import TenantResolver
from mediaforge.config import get_settings
from mediaforge.db.gallery_trash import is_trashed
from mediaforge.db.job_store import IdempotencyConflict
from mediaforge.db.tables import (
    AssetReviewTable,
    AssetStatus,
    AssetTable,
    GalleryTemplateBatchTable,
    JobItemTable,
    JobTable,
)
from mediaforge.models.gallery_template import TemplateBatchProduct
from mediaforge.models.job import BatchSubmitPayload, OutputType, SkuInput, generation_slots
from mediaforge.models.tenant import Tenant
from mediaforge.storage import get_storage

TEMPLATE_JOB_SOURCE = "gallery_template"
TEMPLATE_OUTPUTS = (OutputType.main_image, OutputType.detail_page)
UNAVAILABLE_ASSET = "图库素材不存在、不可访问或未成功生成"
UNSUPPORTED_SLOT = "仅支持图位明确的主图和详情图作为模板"
INVALID_SOURCE = "来源任务的出图配置不完整或不再受支持"

MAX_PRODUCT_IMAGE_BYTES = 16 * 1024 * 1024
MAX_PRODUCT_IMAGE_PIXELS = 20_000_000
UPLOAD_IMAGE_FORMATS = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP"}
GATEWAY_FILE_BASE = "/api/v1/files"
INVALID_PRODUCT_URL = "请使用当前工作区上传的 JPG、PNG 或 WebP 商品图"
INVALID_PRODUCT_IMAGE = "商品图须为有效的静态 JPG、PNG 或 WebP，且不超过 16 MiB 和 2000 万像素"
MISSING_MODEL_PREFERENCE = "请确认模特偏好（自动、女模或男模）"
MISSING_PRODUCT_IMAGE = "未找到已上传的商品图，请重新上传"
PRODUCT_STORAGE_UNAVAILABLE = "暂时无法验证商品图，请稍后重试"

_batches = GalleryTemplateBatchTable.__table__
_assets = AssetTable.__table__
_reviews = AssetReviewTable.__table__
_jobs = JobTable.__table__
_job_items = JobItemTable.__table__


class TemplateItemReceipt(TypedDict):
    asset_id: str
    job_id: str | None
    error: str | None


class TemplateBatchReceipt(TypedDict):
    items: list[TemplateItemReceipt]


class TemplateProductError(ValueError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def _receipt_scope(tenant_id: UUID, created_by: UUID, idempotency_key: UUID):
    return (
        _batches.c.tenant_id == tenant_id,
        _batches.c.created_by == created_by,
        _batches.c.idempotency_key == idempotency_key,
    )


def _request_digest(asset_ids: list[UUID], direction: str, product: TemplateBatchProduct) -> str:
    legacy = product.model_preference is None and not product.hide_model_face
    data = dumps({
        "asset_ids": [str(asset_id) for asset_id in asset_ids],
        "direction": direction,
        "product": product.model_dump(
            mode="json", exclude={"model_preference", "hide_model_face"} if legacy else None,
        ),
    }, sort_keys=True)
    return sha256(data.encode("utf-8")).hexdigest()


def _normalize_product(
    tenant_id: UUID, product: TemplateBatchProduct,
) -> tuple[TemplateBatchProduct, str, str]:
    public_base = get_settings().minio_public_base_url.rstrip("/") or GATEWAY_FILE_BASE
    for base in (public_base, GATEWAY_FILE_BASE):
        prefix = f"{base}/"
        if not product.image_url.startswith(prefix):
            continue
        key = product.image_url.removeprefix(prefix)
        match = re.fullmatch(rf"uploads/{tenant_id}/[0-9a-f]{{32}}\.(jpg|png|webp)", key)
        if match:
            # The worker reads authenticated gateway paths directly from object storage.
            canonical_product = product.model_copy(update={"image_url": f"{GATEWAY_FILE_BASE}/{key}"})
            return canonical_product, key, UPLOAD_IMAGE_FORMATS[match[1]]
    raise TemplateProductError(422, INVALID_PRODUCT_URL)


def _validate_image(data: bytes, image_format: str) -> None:
    if not data or len(data) > MAX_PRODUCT_IMAGE_BYTES:
        raise ValueError("Invalid image byte length")
    with Image.open(BytesIO(data), formats=[image_format]) as image:
        if (
            image.format != image_format
            or min(image.size) < 1
            or image.width * image.height > MAX_PRODUCT_IMAGE_PIXELS
            or getattr(image, "n_frames", 1) != 1
        ):
            raise ValueError("Invalid image geometry or frame count")
        image.verify()
    with Image.open(BytesIO(data), formats=[image_format]) as image:
        image.load()


async def _verify_product_upload(key: str, image_format: str) -> None:
    try:
        storage = get_storage()
    except ValueError as exc:
        raise TemplateProductError(503, PRODUCT_STORAGE_UNAVAILABLE) from exc
    try:
        data = await storage.get_internal(key, max_bytes=MAX_PRODUCT_IMAGE_BYTES)
    except ValueError as exc:
        raise TemplateProductError(422, INVALID_PRODUCT_IMAGE) from exc
    except (BotoCoreError, ClientError, HttpClientError, OSError) as exc:
        raise TemplateProductError(503, PRODUCT_STORAGE_UNAVAILABLE) from exc
    if data is None:
        raise TemplateProductError(404, MISSING_PRODUCT_IMAGE)
    try:
        await asyncio.to_thread(_validate_image, data, image_format)
    except (
        EOFError, OSError, ValueError, SyntaxError, StructError, Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise TemplateProductError(422, INVALID_PRODUCT_IMAGE) from exc


async def _source_assets(connection: AsyncConnection, tenant_id: UUID, asset_ids: list[UUID]):
    rows = await connection.execute(
        select(
            _assets.c.asset_id, _assets.c.sku_id, _assets.c.output_type, _assets.c.platform,
            _jobs.c.input_data,
        )
        .select_from(
            _assets.join(_jobs, _assets.c.job_id == _jobs.c.job_id).outerjoin(
                _reviews, _reviews.c.asset_id == _assets.c.asset_id
            )
        )
        .where(
            _assets.c.asset_id.in_(asset_ids),
            _assets.c.tenant_id == tenant_id,
            _jobs.c.tenant_id == tenant_id,
            _jobs.c.source != "demo",
            or_(
                _assets.c.status == AssetStatus.success,
                and_(_assets.c.status == AssetStatus.failed, _reviews.c.decision == "approved"),
            ),
            _assets.c.file_path.is_not(None),
            _assets.c.file_path != "",
            ~is_trashed(tenant_id, "generated", _assets.c.asset_id),
        )
    )
    return {row.asset_id: row for row in rows}


def _template_payload(asset, direction: str, product: TemplateBatchProduct) -> BatchSubmitPayload:
    if asset.output_type not in TEMPLATE_OUTPUTS or not asset.platform:
        raise ValueError(UNSUPPORTED_SLOT)
    source = asset.input_data
    if not isinstance(source, dict) or not isinstance(source.get("skus"), list):
        raise ValueError(INVALID_SOURCE)
    matches = [
        sku for sku in source["skus"]
        if isinstance(sku, dict) and sku.get("sku_id") == asset.sku_id
    ]
    if len(matches) != 1 or not source.get("image_model"):
        raise ValueError(INVALID_SOURCE)
    original = matches[0]
    source_platforms = original.get("target_platforms")
    source_outputs = original.get("output_types")
    source_skips = original.get("skipped_image_slots", [])
    if any(
        not isinstance(values, list) or not all(isinstance(value, str) for value in values)
        for values in (source_platforms, source_outputs, source_skips)
    ):
        raise ValueError(INVALID_SOURCE)

    selected = (asset.output_type, asset.platform)
    if selected not in generation_slots(source_platforms, source_outputs, source_skips):
        raise ValueError(UNSUPPORTED_SLOT)

    platform = asset.platform.split(":", 1)[0]
    output_types = [asset.output_type]
    technical_options = {
        key: original[key] for key in ("aspect_ratio", "image_size", "market") if key in original
    }
    try:
        sku = SkuInput.model_validate({
            **technical_options,
            "sku_id": product.sku_id,
            "product_image_url": product.image_url,
            "product_name": product.product_name,
            "category": product.category,
            "model_preference": product.model_preference,
            "gallery_hide_model_face": product.hide_model_face,
            "target_platforms": [platform],
            "output_types": output_types,
            "skipped_image_slots": [
                f"{output}:{key}" for output, key in generation_slots([platform], output_types)
                if (output, key) != selected
            ],
            "reference_mode": "none",
            "gallery_reference_asset_id": asset.asset_id,
            "gallery_reference_direction": direction,
        })
        payload = BatchSubmitPayload.model_validate({
            **{key: source[key] for key in ("image_model", "priority") if key in source},
            "skus": [sku],
        })
    except ValidationError as exc:
        raise ValueError(INVALID_SOURCE) from exc
    planned = generation_slots(sku.target_platforms, sku.output_types, sku.skipped_image_slots)
    if planned != [selected]:
        raise ValueError(UNSUPPORTED_SLOT)
    return payload


class GalleryTemplateStore:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def get_receipt(
        self, tenant_id: UUID, created_by: UUID, idempotency_key: UUID,
    ) -> TemplateBatchReceipt | None:
        scope = _receipt_scope(tenant_id, created_by, idempotency_key)
        async with self.engine.connect() as connection:
            return await connection.scalar(select(_batches.c.result).where(*scope))

    async def create_batch(
        self,
        tenant: Tenant,
        created_by: UUID,
        idempotency_key: UUID,
        asset_ids: list[UUID],
        direction: str,
        product: TemplateBatchProduct,
    ) -> tuple[TemplateBatchReceipt, dict[str, BatchSubmitPayload]]:
        """Persist the receipt and its new jobs together; only the winner gets dispatch work."""
        scope = _receipt_scope(tenant.tenant_id, created_by, idempotency_key)
        product, product_key, image_format = _normalize_product(tenant.tenant_id, product)
        digest = _request_digest(asset_ids, direction, product)
        result: TemplateBatchReceipt = {"items": []}
        pending: dict[str, BatchSubmitPayload] = {}
        now = datetime.now(UTC)

        async with self.engine.begin() as connection:
            insert = sqlite_insert if connection.dialect.name == "sqlite" else postgres_insert
            claim = (
                insert(_batches)
                .values(
                    tenant_id=tenant.tenant_id, created_by=created_by,
                    idempotency_key=idempotency_key, request_digest=digest,
                    result=result, created_at=now,
                )
                .on_conflict_do_nothing(index_elements=list(_batches.primary_key.columns))
                .returning(_batches.c.idempotency_key)
            )
            if await connection.scalar(claim) is None:
                prior = (await connection.execute(
                    select(_batches.c.request_digest, _batches.c.result).where(*scope)
                )).one()
                if prior.request_digest != digest:
                    raise IdempotencyConflict("提交标识已经绑定另一份图库模板配置")
                return prior.result, pending

            if product.model_preference is None:
                raise TemplateProductError(422, MISSING_MODEL_PREFERENCE)

            resolver = TenantResolver()
            resolver.check_quota(tenant, len(asset_ids))
            await _verify_product_upload(product_key, image_format)
            sources = await _source_assets(connection, tenant.tenant_id, asset_ids)
            for asset_id in asset_ids:
                item: TemplateItemReceipt = {
                    "asset_id": str(asset_id), "job_id": None, "error": None,
                }
                result["items"].append(item)
                asset = sources.get(asset_id)
                if asset is None:
                    item["error"] = UNAVAILABLE_ASSET
                    continue
                try:
                    payload = _template_payload(asset, direction, product)
                    resolver.check_model_allowed(tenant, payload.image_model.value)
                except ValueError as exc:
                    item["error"] = str(exc)
                    continue

                job_id = uuid4()
                await connection.execute(_jobs.insert().values(
                    job_id=job_id,
                    tenant_id=tenant.tenant_id,
                    created_by=created_by if created_by.int else None,
                    source=TEMPLATE_JOB_SOURCE,
                    total_skus=1,
                    input_data=payload.model_dump(mode="json"),
                    created_at=now,
                ))
                await connection.execute(_job_items.insert().values(
                    job_id=job_id, sku_id=product.sku_id, status="pending", updated_at=now,
                ))
                item["job_id"] = str(job_id)
                pending[str(job_id)] = payload

            await connection.execute(_batches.update().where(*scope).values(result=result))
        return result, pending

    async def save_dispatch_receipt(
        self,
        tenant_id: UUID,
        created_by: UUID,
        idempotency_key: UUID,
        result: TemplateBatchReceipt,
    ) -> None:
        async with self.engine.begin() as connection:
            scope = _receipt_scope(tenant_id, created_by, idempotency_key)
            await connection.execute(_batches.update().where(*scope).values(result=result))

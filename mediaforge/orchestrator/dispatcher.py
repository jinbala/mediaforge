from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from kombu.exceptions import OperationalError
from loguru import logger
from sqlalchemy import select

from mediaforge.auth.tenant import TenantResolver
from mediaforge.db.engine import get_engine
from mediaforge.db.job_store import IdempotencyConflict, JobStore
from mediaforge.db.product_catalog import find_visible_products
from mediaforge.db.redis_client import get_redis
from mediaforge.db.tables import TenantImageProviderTable
from mediaforge.models.job import BatchSubmitPayload, generation_slots
from mediaforge.models.tenant import Tenant
from mediaforge.observability.cost_tracker import CostTracker, image_cost_estimate
from mediaforge.orchestrator.tasks import process_sku
from mediaforge.workers.openrouter_client import get_image_models


async def quote_generation(store: JobStore, tenant: Tenant, payload: BatchSubmitPayload) -> dict:
    model_alias = payload.image_model.value
    provider = TenantImageProviderTable.__table__
    async with store.engine.connect() as connection:
        custom_model = await connection.scalar(select(provider.c.model_id).where(
            provider.c.tenant_id == tenant.tenant_id, provider.c.is_active.is_(True), provider.c.model_alias == model_alias,
        ))
    model = custom_model or get_image_models().get(model_alias, model_alias)
    return image_cost_estimate(payload, model, custom=custom_model is not None)


async def dispatch_job_items(
    store: JobStore, job_id: str, tenant_id: str, payload: BatchSubmitPayload,
) -> None:
    await store.start_job(job_id)
    stale_before = datetime.now(timezone.utc) - timedelta(minutes=2)
    for sku in payload.skus:
        claim = await store.claim_dispatch(job_id, sku.sku_id, stale_before)
        if claim is None:
            continue
        claimed_at, repair = claim
        args = [job_id, tenant_id, sku.model_dump(mode="json"), payload.image_model.value, payload.video_model.value]
        if repair:
            args.append(repair)
        try:
            process_sku.apply_async(
                args=args,
                queue=payload.priority,
                routing_key=payload.priority,
                task_id=str(uuid5(NAMESPACE_URL, f"mediaforge:{job_id}:{sku.sku_id}")),
            )
        except OperationalError:
            logger.warning("Queue acknowledgement unknown for job {} SKU {}", job_id, sku.sku_id)
            await store.record_dispatch(job_id, sku.sku_id, claimed_at, acknowledged=False)
        else:
            await store.record_dispatch(job_id, sku.sku_id, claimed_at, acknowledged=True)


async def dispatch_generation_job(
    tenant: Tenant,
    payload: BatchSubmitPayload,
    store: JobStore | None = None,
    *,
    idempotency_key: str | None = None,
    created_by: str | None = None,
    source: str = "batch",
) -> str:
    """Create and dispatch one durable batch job from API or Agent."""
    resolver = TenantResolver()
    resolver.check_quota(tenant, payload.total_skus)
    requested_outputs = {output for sku in payload.skus for output in sku.output_types}
    if requested_outputs.intersection(
        {"main_image", "detail_page", "pdd_white_background", "social"}
    ):
        resolver.check_model_allowed(tenant, payload.image_model.value)
    if "video" in requested_outputs:
        resolver.check_model_allowed(tenant, payload.video_model.value)

    if store is None:
        store = JobStore(get_engine(), await get_redis())
    tenant_id = str(tenant.tenant_id)
    if idempotency_key:
        existing = await store.get_job_by_idempotency(tenant_id, idempotency_key)
        if existing:
            if source == "batch" and BatchSubmitPayload.model_validate(existing["input_data"]) != payload:
                raise IdempotencyConflict("提交标识已经绑定另一份配置，请查看原任务回执")
            return str(existing["job_id"])
    if payload.max_cost_usd is not None:
        quote = await quote_generation(store, tenant, payload)
        upper_bound = quote["maximum_usd"]
        if upper_bound is None:
            raise ValueError("当前模型没有报价，请更换模型或清除图片预算")
        if upper_bound > payload.max_cost_usd:
            raise ValueError(f"图片估算上限 USD {upper_bound:.2f} 超出预算，请调整图位或重试上限")
    for sku in payload.skus:
        if "pdd_white_background" in sku.output_types and "pinduoduo" not in sku.target_platforms:
            raise ValueError(f"{sku.sku_id} 的白底图需要选择拼多多")
        if sku.source_product_id:
            products = await find_visible_products(tenant.tenant_id, document_id=sku.source_product_id)
            if not products or products[0]["image_url"] != sku.product_image_url:
                raise ValueError(f"{sku.sku_id} 的商品原图已变更或不可用，请重新选择")
    created = True
    if idempotency_key:
        job_id, created = await store.create_job_idempotent(
            tenant_id,
            payload,
            idempotency_key=idempotency_key,
            created_by=created_by,
            source=source,
        )
    else:
        job_id = await store.create_job(tenant_id=tenant_id, payload=payload)

    if not created:
        return job_id

    model_name = get_image_models().get(payload.image_model.value, payload.image_model.value)
    await CostTracker().record(
        tenant_id, job_id, [{"model": model_name, "count": sum(
            len(generation_slots(sku.target_platforms, sku.output_types, sku.skipped_image_slots))
            for sku in payload.skus
        )}]
    )

    await dispatch_job_items(store, job_id, tenant_id, payload)
    return job_id

import asyncio
import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from kombu.exceptions import OperationalError
from loguru import logger
from pydantic import BaseModel, Field, ValidationError
from redis.asyncio import Redis
from sqlalchemy import String, cast, func, or_, select

from mediaforge.auth.tenant import TenantResolver
from mediaforge.db.job_store import JobStore, current_asset_results
from mediaforge.db.product_catalog import product_scope
from mediaforge.db.tables import AssetReviewTable, AssetTable, AuditLogTable, JobItemTable, JobTable, ProductTable
from mediaforge.gateway.dependencies import get_admin_tenant, get_current_user, get_job_store, get_operator_tenant, get_redis_client, get_tenant_only
from mediaforge.models.job import BatchSubmitPayload
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.orchestrator.dispatcher import dispatch_generation_job, dispatch_job_items, quote_generation
from mediaforge.orchestrator.onboarding import open_review_sample
from mediaforge.orchestrator.tasks import process_sku
from mediaforge.workers.platform_rules import platform_rule_version

router = APIRouter(prefix="/api/v1/tasks")
_ACTIVE_JOB_STATUSES = ("pending", "running")
_RETRYABLE_STATUSES = {"failed", "partial_fail"}
_TERMINAL_STATUSES = {"done", *_RETRYABLE_STATUSES}


class ImageRepairRequest(BaseModel):
    asset_ids: list[UUID] = Field(min_length=1)
    instruction: str = Field(default="", max_length=500)


class TaskRetryRequest(BaseModel):
    without_assets_only: bool = False


class FailedTaskCleanup(BaseModel):
    job_ids: list[UUID] = Field(min_length=1, max_length=100)


class JobControl(BaseModel):
    action: Literal["pause", "resume", "cancel"]


_WAITING = ("pending", "dispatching", "dispatch_unknown", "queued", "retrying", "repair_pending", "repair_retrying")
_RUNNING = ("running", "repair_running")
_TASK_ACTIONS = (
    "task_pause", "task_resume", "task_cancel",
    "task_repair_requested", "task_repair_completed", "task_repair_remaining", "task_repair_queue_failed",
)
_ERROR_GROUPS = {
    "original_missing": ("缺少商品原图", "商品原图不可用", "source product image is required"),
    "provider": ("api key", "401", "403", "配置", "unsupported model", "unsupported size"),
    "platform_rule": ("platform rule", "平台规则", "平台规格", "图片比例不符"),
    "timed_out": ("timeout", "timed out", "超时"),
}


def _exception_code(error: str | None) -> str:
    detail = (error or "").lower()
    for code, terms in _ERROR_GROUPS.items():
        if any(term in detail for term in terms):
            return code
    return "generation_failed"


def _follow_up_conditions(job, retry):
    # PostgreSQL renders dashed UUIDs and SQLite stores the same UUIDs without dashes.
    parent_key = "retry:" + func.replace(cast(job.c.job_id, String), "-", "")
    return (
        retry.c.tenant_id == job.c.tenant_id,
        retry.c.source == "retry",
        func.replace(retry.c.idempotency_key, "-", "") == parent_key,
    )


def _sku_has_follow_up(job, item):
    retry = job.alias("retry")
    retry_item = item.alias("retry_item")
    return select(retry_item.c.job_id).select_from(
        retry.join(retry_item, retry_item.c.job_id == retry.c.job_id)
    ).where(
        *_follow_up_conditions(job, retry),
        retry_item.c.sku_id == item.c.sku_id,
        retry_item.c.status != "cancelled",
    ).correlate(job, item).exists()


@router.get("/exceptions")
async def task_exceptions(
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
):
    item, job = JobItemTable.__table__, JobTable.__table__
    now = datetime.now(timezone.utc)
    async with store.engine.connect() as connection:
        rows = (await connection.execute(
            select(item.c.job_id, item.c.sku_id, item.c.status, item.c.error_msg, item.c.updated_at)
            .select_from(item.join(job, item.c.job_id == job.c.job_id))
            .where(job.c.tenant_id == tenant.tenant_id, or_(
                item.c.status == "dispatch_unknown",
                item.c.status.in_(_WAITING) & (item.c.updated_at < now - timedelta(minutes=15)),
                item.c.status.in_(_RUNNING) & (item.c.updated_at < now - timedelta(hours=1)),
                item.c.status.in_(_RETRYABLE_STATUSES) & (item.c.updated_at >= now - timedelta(days=30))
                & ~_sku_has_follow_up(job, item),
            )).order_by(item.c.updated_at.desc(), item.c.job_id, item.c.sku_id).limit(101)
        )).mappings().all()
    exceptions = []
    for row in rows[:100]:
        status = row["status"]
        code = (
            "dispatch_unknown" if status == "dispatch_unknown" else
            "queue_delayed" if status in _WAITING else
            "execution_stalled" if status in _RUNNING else _exception_code(row["error_msg"])
        )
        exceptions.append({
            "id": f'{row["job_id"]}:{row["sku_id"]}', "job_id": row["job_id"],
            "sku_id": row["sku_id"], "code": code, "updated_at": row["updated_at"],
        })
    return {"items": exceptions, "has_more": len(rows) > 100}


@router.get("/{job_id}/exception-history")
async def task_exception_history(
    job_id: UUID,
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
):
    job = JobTable.__table__
    audit = AuditLogTable.__table__
    async with store.engine.connect() as connection:
        exists = (await connection.execute(select(job.c.job_id).where(
            job.c.job_id == job_id, job.c.tenant_id == tenant.tenant_id,
        ))).scalar_one_or_none()
        if exists is None:
            raise HTTPException(404, "任务不存在")
        rows = (await connection.execute(
            select(audit.c.log_id, audit.c.action, audit.c.user_id, audit.c.created_at, audit.c.metadata)
            .where(
                audit.c.tenant_id == tenant.tenant_id, audit.c.metadata["job_id"].as_string() == str(job_id),
                audit.c.action.in_(_TASK_ACTIONS),
            ).order_by(audit.c.created_at.desc(), audit.c.log_id.desc()).limit(51)
        )).mappings().all()
        retry = (await connection.execute(select(job.c.job_id, job.c.created_at, job.c.created_by).where(
            job.c.tenant_id == tenant.tenant_id, job.c.source == "retry",
            job.c.idempotency_key == f"retry:{job_id}",
        ))).mappings().one_or_none()
    items = []
    for row in rows:
        data = row["metadata"]
        items.append({
            "id": row["log_id"], "action": row["action"], "actor_id": row["user_id"], "at": row["created_at"],
            "repair_id": data.get("repair_id"), "sku_ids": data.get("skus", [data["sku_id"]] if "sku_id" in data else []),
            "requested_assets": len(data["assets"]) if "assets" in data else None,
            "completed_assets": data.get("completed_assets"), "failed_assets": data.get("failed_assets"),
            "retry_job_id": None,
        })
    if retry:
        items.append({
            "id": retry["job_id"], "action": "task_retry", "actor_id": retry["created_by"], "at": retry["created_at"],
            "repair_id": None, "sku_ids": [], "requested_assets": None, "completed_assets": None,
            "failed_assets": None, "retry_job_id": retry["job_id"],
        })
        items.sort(key=lambda entry: (entry["at"], str(entry["id"])), reverse=True)
    return {"items": items[:50], "has_more": len(items) > 50}


@router.get("/{job_id}/diagnostics")
async def task_diagnostics(
    job_id: UUID,
    tenant: Tenant = Depends(get_admin_tenant),
    store: JobStore = Depends(get_job_store),
):
    try:
        job = await store.get_job(str(job_id))
    except ValueError as exc:
        raise HTTPException(404, "任务不存在") from exc
    if job["tenant_id"] != tenant.tenant_id:
        raise HTTPException(404, "任务不存在")
    queue = (job.get("input_data") or {}).get("priority", "normal")
    items = await store.get_job_items(str(job_id))
    audit = AuditLogTable.__table__
    async with store.engine.connect() as connection:
        actions = (await connection.execute(
            select(audit.c.action, audit.c.user_id, audit.c.created_at).where(
                audit.c.tenant_id == tenant.tenant_id, audit.c.metadata["job_id"].as_string() == str(job_id),
                audit.c.action.in_(_TASK_ACTIONS),
            ).order_by(audit.c.created_at.desc()).limit(100)
        )).mappings().all()
    return {
        "job_id": job_id, "status": job["status"], "control_state": job["control_state"],
        "queue": queue if queue in ("high", "normal", "low") else "unknown",
        "created_at": job["created_at"], "started_at": job["started_at"], "finished_at": job["finished_at"],
        "actions": [dict(row) for row in actions],
        "items": [{
            "sku_id": row["sku_id"], "status": row["status"], "updated_at": row["updated_at"],
            "completed_assets": row["completed_assets"], "failed_assets": row["failed_assets"],
            "error_group": _exception_code(row["error_msg"]) if row["status"] in _RETRYABLE_STATUSES else None,
        } for row in items],
    }


@router.get("")
async def list_tasks(
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
    limit: int = Query(50, ge=1, le=100),
    page: int = Query(1, ge=1, le=100000),
    sku: str | None = Query(None, max_length=255),
    status: Literal["pending", "running", "done", "failed", "partial_fail"] | None = None,
    platform: str | None = Query(None, max_length=32),
    start_date: date | None = None,
    end_date: date | None = None,
    since: datetime | None = None,
):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")
    if end_date == date.max:
        raise HTTPException(status_code=422, detail="结束日期超出可查询范围")
    if since and since.tzinfo is None:
        raise HTTPException(status_code=422, detail="时间窗必须包含时区")
    if start_date:
        start = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
        since = max(since, start) if since else start
    until = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone.utc) if end_date else None
    try:
        jobs = await store.list_jobs_for_tenant(
            str(tenant.tenant_id), limit=limit + 1, include_input_data=True, offset=(page - 1) * limit,
            sku=sku.strip() if sku else None, status=status, platform=platform, since=since, until=until,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid tenant ID") from exc
    return {
        "page": page,
        "has_next": len(jobs) > limit,
        "jobs": [
            {
                "job_id": str(job["job_id"]),
                "status": job["status"],
                "control_state": job.get("control_state", "active"),
                "total_skus": job["total_skus"],
                "done_skus": job["done_skus"],
                "platforms": list(dict.fromkeys(
                    platform
                    for sku in ((job.get("input_data") or {}).get("skus") or [])
                    for platform in (sku.get("target_platforms") or [])
                )),
                "created_at": job["created_at"].isoformat() if job["created_at"] else None,
            }
            for job in jobs[:limit]
        ]
    }


@router.get("/overview")
async def task_overview(
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
):
    """Action-oriented dashboard data for the current tenant."""
    job = JobTable.__table__
    asset = AssetTable.__table__
    item = JobItemTable.__table__
    review = AssetReviewTable.__table__
    since = datetime.now(timezone.utc) - timedelta(days=7)
    tenant_jobs = (job.c.tenant_id == tenant.tenant_id, job.c.source != "demo")
    tenant_assets = (
        asset.c.tenant_id == tenant.tenant_id,
        asset.c.job_id.in_(select(job.c.job_id).where(*tenant_jobs)),
    )
    job_items = select(item.c.job_id).where(item.c.job_id == job.c.job_id).correlate(job)
    open_failed_items = job_items.where(
        item.c.status.in_(_RETRYABLE_STATUSES), ~_sku_has_follow_up(job, item),
    ).exists()
    retry = job.alias("legacy_retry")
    active_follow_up = select(retry.c.job_id).where(
        *_follow_up_conditions(job, retry), retry.c.status.in_(_ACTIVE_JOB_STATUSES),
    ).correlate(job).exists()
    async with store.engine.connect() as connection:
        jobs = (
            await connection.execute(
                select(job)
                .where(*tenant_jobs)
                .order_by(job.c.created_at.desc())
                .limit(100)
            )
        ).mappings().all()
        attention_jobs = (await connection.execute(
            select(job).where(
                *tenant_jobs,
                job.c.status.in_(_RETRYABLE_STATUSES),
                or_(open_failed_items, ~job_items.exists() & ~active_follow_up),
            ).order_by(job.c.created_at.desc()).limit(8)
        )).mappings().all()
        window_jobs = (await connection.execute(select(
            job.c.input_data, job.c.started_at, job.c.finished_at,
        ).where(*tenant_jobs, job.c.created_at >= since))).mappings().all()
        active_count = await connection.scalar(select(func.count()).select_from(job).where(
            *tenant_jobs, job.c.status.in_(_ACTIVE_JOB_STATUSES),
        ))
        review_counts = (await connection.execute(select(
            func.count().label("total"),
            func.count().filter(review.c.decision == "approved").label("approved"),
        ).select_from(review.join(asset, asset.c.asset_id == review.c.asset_id)).where(
            *tenant_assets, review.c.updated_at >= since,
        ))).mappings().one()
        recent_assets = (
            await connection.execute(
                select(asset)
                .where(
                    *tenant_assets,
                    asset.c.status == "success",
                    asset.c.file_path.isnot(None),
                )
                .order_by(asset.c.created_at.desc())
                .limit(12)
            )
        ).mappings().all()
        seven_day_assets = int(
            (
                await connection.execute(
                    select(func.count()).select_from(asset).where(
                        *tenant_assets,
                        asset.c.created_at >= since,
                        asset.c.status == "success",
                    )
                )
            ).scalar_one()
        )
        contexts = (
            await connection.execute(
                select(item.c.generation_context)
                .select_from(item.join(job, item.c.job_id == job.c.job_id))
                .where(*tenant_jobs, item.c.updated_at >= since)
            )
        ).scalars().all()
        asset_stats = (
            await connection.execute(
                select(
                    asset.c.model_used,
                    asset.c.platform,
                    asset.c.status,
                    func.count().label("count"),
                )
                .where(*tenant_assets, asset.c.created_at >= since)
                .group_by(asset.c.model_used, asset.c.platform, asset.c.status)
            )
        ).mappings().all()

    initial_passes = []
    final_passes = []
    for context in contexts:
        grouped: dict[tuple[str, str], list[bool]] = {}
        for result in (context or {}).get("quality_results", []):
            platform = result.get("asset", "")
            output = result.get("output_type")
            if "passed" in result and platform.split(":")[-1] != "detail_set" and output:
                if not result.get("checked_at") or result["checked_at"] >= since.isoformat():
                    grouped.setdefault((output, platform), []).append(bool(result["passed"]))
        for attempts in grouped.values():
            initial_passes.append(attempts[0])
            final_passes.append(attempts[-1])
    durations = [
        (row["finished_at"] - row["started_at"]).total_seconds()
        for row in window_jobs
        if row["started_at"] and row["finished_at"]
    ]
    model_totals: dict[str, dict[str, int]] = {}
    platform_totals: dict[str, int] = {}
    estimated_cost_usd = 0.0
    unknown_rate_assets = 0
    from mediaforge.observability.cost_tracker import CostTracker

    rates = CostTracker.MODEL_RATES
    for row in asset_stats:
        model = row["model_used"]
        count = int(row["count"])
        bucket = model_totals.setdefault(model, {"total": 0, "success": 0})
        bucket["total"] += count
        if str(row["status"]) == "success":
            bucket["success"] += count
            platform = str(row["platform"] or "unknown").split(":", 1)[0]
            platform_totals[platform] = platform_totals.get(platform, 0) + count
        model_rate = rates.get(model, {})
        rate = model_rate.get("per_image", model_rate.get("per_video"))
        if rate is None:
            unknown_rate_assets += count
        else:
            estimated_cost_usd += count * rate

    reference_counts: dict[str, int] = {}
    for row in window_jobs:
        for sku in (row.get("input_data") or {}).get("skus") or []:
            reference = sku.get("ref_sku_id")
            if reference:
                reference_counts[reference] = reference_counts.get(reference, 0) + 1

    def job_summary(row):
        payload = row.get("input_data") or {}
        skus = payload.get("skus") or []
        first = skus[0] if skus else {}
        return {
            "job_id": str(row["job_id"]),
            "status": str(row["status"]),
            "total_skus": row["total_skus"],
            "done_skus": row["done_skus"],
            "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            "product_name": first.get("product_name") or first.get("sku_id") or "未命名商品",
            "sku_id": first.get("sku_id") or "",
            "product_image_url": first.get("product_image_url") or "",
            "platforms": first.get("target_platforms") or [],
        }

    return {
        "active_jobs": [job_summary(row) for row in jobs if row["status"] in _ACTIVE_JOB_STATUSES],
        "attention_jobs": [job_summary(row) for row in attention_jobs],
        "recent_jobs": [job_summary(row) for row in jobs[:10]],
        "recent_assets": [
            {
                "asset_id": str(row["asset_id"]),
                "job_id": str(row["job_id"]),
                "sku_id": row["sku_id"],
                "output_type": row["output_type"],
                "platform": row["platform"],
                "file_path": row["file_path"],
                "created_at": row["created_at"].isoformat() if row["created_at"] else None,
            }
            for row in recent_assets
        ],
        "metrics": {
            "since": since.isoformat(),
            "task_count_7d": len(window_jobs),
            "generated_assets_7d": seven_day_assets,
            "quality_pass_rate_7d": round(sum(initial_passes) * 100 / len(initial_passes)) if initial_passes else None,
            "final_quality_pass_rate_7d": round(sum(final_passes) * 100 / len(final_passes)) if final_passes else None,
            "quality_slots_7d": len(initial_passes),
            "manual_review_total_7d": review_counts["total"],
            "manual_review_approved_7d": review_counts["approved"],
            "average_duration_seconds_7d": round(sum(durations) / len(durations)) if durations else None,
            "duration_samples_7d": len(durations),
            "active_jobs": active_count,
        },
        "analytics": {
            "estimated_cost_usd_7d": round(estimated_cost_usd, 2),
            "unknown_rate_assets_7d": unknown_rate_assets,
            "platforms": [
                {"name": name, "count": count}
                for name, count in sorted(platform_totals.items(), key=lambda item: item[1], reverse=True)
            ],
            "models": [
                {
                    "name": name,
                    "total": values["total"],
                    "success_rate": round(values["success"] * 100 / values["total"]) if values["total"] else 0,
                }
                for name, values in sorted(model_totals.items(), key=lambda item: item[1]["total"], reverse=True)
            ],
            "references": [
                {"sku_id": sku_id, "count": count}
                for sku_id, count in sorted(reference_counts.items(), key=lambda item: item[1], reverse=True)[:5]
            ],
        },
    }


@router.post("/review-sample")
async def create_review_sample(
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
    actor: User = Depends(get_current_user),
):
    try:
        job_id = await open_review_sample(store, tenant.tenant_id, actor.user_id)
    except (BotoCoreError, ClientError, ValueError, OSError) as exc:
        raise HTTPException(503, "无法保存示例，请检查对象存储") from exc
    return {"job_id": job_id}


@router.get("/{job_id}")
async def get_task(
    job_id: str,
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
):
    try:
        job = await store.get_job(job_id)
    except ValueError as exc:
        raise HTTPException(404, "任务不存在") from exc
    if str(job["tenant_id"]) != str(tenant.tenant_id):
        raise HTTPException(status_code=403, detail="Forbidden")
    assets = await store.get_assets_for_job(job_id)
    job_items = await store.get_job_items(job_id)
    legacy_retry = await store.get_job_by_idempotency(str(tenant.tenant_id), f"retry:{job_id}")
    input_data = job.get("input_data") or {}
    ref_sku_ids = {
        sku.get("ref_sku_id")
        for sku in input_data.get("skus", [])
        if sku.get("ref_sku_id") and not sku.get("ref_product_id")
    }
    ref_product_ids = {sku["ref_product_id"] for sku in input_data.get("skus", []) if sku.get("ref_product_id")}
    reference_products = {}
    if ref_sku_ids or ref_product_ids:
        table = ProductTable.__table__
        legacy_rows: dict[str, list[dict]] = {}
        async with store.engine.connect() as connection:
            rows = (
                await connection.execute(
                    select(
                        table.c.document_id, table.c.sku_code,
                        table.c.image_url,
                        table.c.description,
                        table.c.category,
                    ).where(product_scope("all", tenant.tenant_id), or_(
                        table.c.document_id.in_(ref_product_ids), table.c.sku_code.in_(ref_sku_ids),
                    ))
                )
            ).mappings()
            for row in rows:
                if row["document_id"] in ref_product_ids:
                    reference_products[row["document_id"]] = dict(row)
                if row["sku_code"] in ref_sku_ids:
                    legacy_rows.setdefault(row["sku_code"], []).append(dict(row))
        reference_products.update({code: matches[0] for code, matches in legacy_rows.items() if len(matches) == 1})

    return {
        "job_id": job_id,
        "is_demo": job["source"] == "demo",
        "status": job["status"],
        "control_state": job["control_state"],
        "total_skus": job["total_skus"],
        "done_skus": job["done_skus"],
        "input_data": input_data,
        "reference_products": reference_products,
        "created_at": job["created_at"].isoformat() if job.get("created_at") else None,
        "started_at": job["started_at"].isoformat() if job.get("started_at") else None,
        "finished_at": job["finished_at"].isoformat() if job.get("finished_at") else None,
        "assets": assets,
        "job_items": job_items,
        "legacy_retry": (
            {"job_id": str(legacy_retry["job_id"]), "status": legacy_retry["status"]}
            if legacy_retry and legacy_retry["source"] == "retry" else None
        ),
    }


@router.get("/{job_id}/generation-settings")
async def compare_generation_settings(
    job_id: UUID,
    tenant: Tenant = Depends(get_tenant_only),
    store: JobStore = Depends(get_job_store),
):
    try:
        job = await store.get_job(str(job_id))
    except ValueError as exc:
        raise HTTPException(404, "任务不存在") from exc
    if job["tenant_id"] != tenant.tenant_id:
        raise HTTPException(404, "任务不存在")
    try:
        payload = BatchSubmitPayload.model_validate(job["input_data"])
    except ValidationError as exc:
        raise HTTPException(422, "历史任务缺少可复用的配置") from exc
    quote = await quote_generation(store, tenant, payload)
    platforms = {platform for sku in payload.skus for platform in sku.target_platforms}
    return {"model_id": quote["model_id"], "rules": {platform: platform_rule_version(platform) for platform in platforms}}


@router.post("/{job_id}/control")
async def control_task(
    job_id: UUID,
    request: JobControl,
    tenant: Tenant = Depends(get_operator_tenant),
    store: JobStore = Depends(get_job_store),
    actor: User = Depends(get_current_user),
):
    try:
        result = await store.control_job(str(job_id), str(tenant.tenant_id), request.action, actor_id=actor.user_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    input_data = result.pop("input_data")
    if request.action == "resume" and result["affected_skus"]:
        await dispatch_job_items(store, str(job_id), str(tenant.tenant_id), BatchSubmitPayload.model_validate(input_data))
    return result


@router.post("/{job_id}/repair-images", status_code=202)
async def repair_images(
    job_id: UUID,
    request: ImageRepairRequest,
    tenant: Tenant = Depends(get_operator_tenant),
    store: JobStore = Depends(get_job_store),
    actor: User = Depends(get_current_user),
):
    job_id_str = str(job_id)
    tenant_id = str(tenant.tenant_id)
    try:
        job = await store.get_job(job_id_str)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    if str(job["tenant_id"]) != tenant_id:
        raise HTTPException(status_code=403, detail="无权操作该任务")
    try:
        payload = BatchSubmitPayload.model_validate(job.get("input_data"))
    except ValidationError as exc:
        raise HTTPException(status_code=409, detail="原任务的提交配置已无法使用") from exc
    try:
        TenantResolver().check_model_allowed(tenant, payload.image_model.value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    skus = {sku.sku_id: sku for sku in payload.skus}
    repair_id = str(uuid4())
    try:
        selected = await store.reserve_image_repair(
            job_id_str, tenant_id, set(request.asset_ids), skus, repair_id,
            actor_id=actor.user_id, instruction=request.instruction.strip(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    queued_images = 0
    unqueued_images = 0
    for sku_id, assets in selected.items():
        outputs: dict[str, list[str]] = {}
        for asset in assets:
            outputs.setdefault(asset["output_type"], []).append(asset["platform"])
        try:
            process_sku.apply_async(
                args=[
                    job_id_str,
                    tenant_id,
                    skus[sku_id].model_dump(mode="json"),
                    payload.image_model.value,
                    payload.video_model.value,
                    {"id": repair_id, "outputs": outputs, "instruction": request.instruction.strip()},
                ],
                queue=payload.priority,
                routing_key=payload.priority,
            )
            queued_images += len(assets)
        except OperationalError:
            logger.exception("Unable to queue image repair {} SKU {}", job_id, sku_id)
            await store.fail_unqueued_image_repair(job_id_str, sku_id, repair_id)
            unqueued_images += len(assets)
    if not queued_images:
        raise HTTPException(status_code=503, detail="补生成队列暂时不可用，请重试")
    return {"queued_images": queued_images, "unqueued_images": unqueued_images}


@router.post("/{job_id}/retry", status_code=202)
async def retry_task(
    job_id: UUID,
    request: TaskRetryRequest | None = None,
    tenant: Tenant = Depends(get_operator_tenant),
    store: JobStore = Depends(get_job_store),
    actor: User = Depends(get_current_user),
):
    original_id = str(job_id)
    try:
        job = await store.get_job(original_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    if str(job["tenant_id"]) != str(tenant.tenant_id):
        raise HTTPException(status_code=403, detail="无权操作该任务")
    if job["status"] not in _RETRYABLE_STATUSES:
        raise HTTPException(status_code=409, detail="只有失败或部分失败的任务可以重试")

    try:
        payload = BatchSubmitPayload.model_validate(job.get("input_data"))
    except ValidationError as exc:
        raise HTTPException(status_code=409, detail="原任务的提交配置已无法使用") from exc

    items = await store.get_job_items(original_id)
    if items:
        failed_ids = {item["sku_id"] for item in items if item["status"] in _RETRYABLE_STATUSES}
    elif job["status"] == "failed":
        failed_ids = {sku.sku_id for sku in payload.skus}
    else:
        # Older batches stored outcomes only as assets.
        assets = await store.get_assets_for_job(original_id)
        successful_ids = {asset["sku_id"] for asset in assets if asset["status"] == "success"}
        failed_ids = {asset["sku_id"] for asset in assets if asset["status"] == "failed"}
        failed_ids.update(sku.sku_id for sku in payload.skus if sku.sku_id not in successful_ids)
    if request and request.without_assets_only:
        represented = {
            asset["sku_id"]
            for asset in current_asset_results(await store.get_assets_for_job(original_id))
        }
        failed_ids.difference_update(represented)

    skus = [sku for sku in payload.skus if sku.sku_id in failed_ids]
    if not skus:
        raise HTTPException(status_code=409, detail="任务中没有可重试的商品")
    try:
        retry_id = await dispatch_generation_job(
            tenant,
            payload.model_copy(update={"skus": skus}),
            store,
            idempotency_key=f"retry:{original_id}",
            created_by=str(actor.user_id),
            source="retry",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"job_id": retry_id}


@router.get("/{job_id}/stream")
async def stream_task(
    job_id: str,
    request: Request,
    tenant: Tenant = Depends(get_tenant_only),
    redis: Redis = Depends(get_redis_client),
):
    _MAX_DURATION = 30 * 60  # 30 minutes hard cutoff

    async def event_generator():
        pubsub = redis.pubsub()
        await pubsub.subscribe(f"job:{job_id}")
        start = asyncio.get_running_loop().time()
        last_keepalive = start
        try:
            while True:
                now = asyncio.get_running_loop().time()
                if now - start > _MAX_DURATION:
                    yield "event: timeout\ndata: {}\n\n"
                    break
                if await request.is_disconnected():
                    break
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message:
                    data = message["data"]
                    yield f"event: progress\ndata: {data}\n\n"
                    parsed = json.loads(data)
                    if parsed.get("event") == "done":
                        break
                elif now - last_keepalive >= 15:
                    yield ": keepalive\n\n"
                    last_keepalive = now
                await asyncio.sleep(0.1)
        finally:
            await pubsub.unsubscribe(f"job:{job_id}")
            await pubsub.aclose()

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.delete("/failed")
async def delete_failed_tasks(
    payload: FailedTaskCleanup,
    tenant: Tenant = Depends(get_admin_tenant),
    store: JobStore = Depends(get_job_store),
):
    """Delete only the failed jobs explicitly confirmed by the caller."""
    requested = list(dict.fromkeys(payload.job_ids))
    deleted = await store.delete_failed_jobs(str(tenant.tenant_id), requested)
    deleted_set = set(deleted)
    return {
        "deleted": len(deleted),
        "deleted_ids": deleted,
        "skipped_ids": [str(job_id) for job_id in requested if str(job_id) not in deleted_set],
    }


@router.delete("/{job_id}")
async def delete_task(
    job_id: str,
    tenant: Tenant = Depends(get_admin_tenant),
    store: JobStore = Depends(get_job_store),
):
    """Delete a job. Only terminal-state jobs can be deleted to avoid killing
    running tasks."""
    job = await store.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if str(job["tenant_id"]) != str(tenant.tenant_id):
        raise HTTPException(status_code=403, detail="Forbidden")
    if job["status"] not in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete job in status '{job['status']}'; wait for it to finish.",
        )
    deleted = await store.delete_job(job_id)
    return {"deleted": deleted}

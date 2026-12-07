import asyncio

from celery import Task
from celery.utils.log import get_task_logger

from mediaforge.celery_app import celery_app
from mediaforge.config import get_settings

_task_logger = get_task_logger(__name__)


def _run_async(coro):
    """Run a synchronous Celery task's async work and close clients on its event loop."""

    async def _wrapped():
        try:
            return await coro
        finally:
            from mediaforge.db.engine import close_engine
            from mediaforge.db.redis_client import close_redis
            from mediaforge.http_clients import close_clients

            try:
                await close_engine()
            except Exception:
                pass
            try:
                await close_clients()
            except Exception:
                pass
            try:
                await close_redis()
            except Exception:
                _task_logger.exception("Failed to close worker Redis client")

    return asyncio.run(_wrapped())


async def _get_store():
    from mediaforge.db.engine import get_engine
    from mediaforge.db.job_store import JobStore
    from mediaforge.db.redis_client import get_redis

    return JobStore(get_engine(), await get_redis())


@celery_app.task(
    bind=True,
    name="mediaforge.orchestrator.tasks.process_sku",
    max_retries=None,
    acks_late=True,
)
def process_sku(
    self: Task,
    job_id: str,
    tenant_id: str,
    sku_data: dict,
    image_model: str,
    video_model: str,
    image_repair: dict | None = None,
) -> dict:
    """Process exactly one SKU so retries never replay an entire batch."""
    settings = get_settings()
    sku_id = str(sku_data["sku_id"])
    repair_id = image_repair["id"] if image_repair else None
    started = False
    _task_logger.info("Processing job_id=%s sku=%s", job_id, sku_id)

    async def _run():
        nonlocal started
        store = await _get_store()
        async with store.execution_lock(job_id, sku_id) as acquired:
            if not acquired or not await store.start_job_item(job_id, sku_id, repair_id=repair_id):
                return {"job_id": job_id, "sku_id": sku_id, "status": "skipped"}
            started = True
            return await _generate(store)

    async def _generate(store):
        from mediaforge.db.tables import AssetStatus
        from mediaforge.models.job import AssetOutput
        from mediaforge.orchestrator.batch_graph import build_batch_graph
        from mediaforge.orchestrator.state import JobState

        graph = await build_batch_graph()
        initial = JobState(
            job_id=job_id,
            tenant_id=tenant_id,
            skus=[sku_data],
            total_sku_count=1,
            image_model=image_model,
            active_image_model=image_model,
            video_model=video_model,
            completed=[],
            failed=[],
            logs=[],
            generation_context={},
            generation_mode="strict" if image_repair else "standard",
            retry_count=1 if image_repair else 0,
            status="running",
        )
        repair_context = {}
        if image_repair:
            initial["image_repair"] = image_repair
            items = await store.get_job_items(job_id)
            repair_context = next(
                (item["generation_context"] or {} for item in items if item["sku_id"] == sku_id), {}
            )
        result = await graph.ainvoke(initial)
        completed = [AssetOutput.model_validate(asset) for asset in result.get("completed", [])]
        failed = [AssetOutput.model_validate(asset) for asset in result.get("failed", [])]
        context = result.get("generation_context", {})
        if image_repair:
            context["manual_repair_id"] = repair_id
            context["repair_request"] = image_repair
            context["quality_results"] = (
                (repair_context.get("quality_results") or []) + (context.get("quality_results") or [])
            )
            context["image_attempts"] = (
                (repair_context.get("image_attempts") or []) + (context.get("image_attempts") or [])
            )
        await store.save_job_item_context(job_id, sku_id, context)

        persisted = {}
        if image_repair:
            from mediaforge.db.job_store import current_asset_results

            persisted = {
                (asset["output_type"], asset["platform"]): asset
                for asset in current_asset_results(await store.get_assets_for_job(job_id, sku_id=sku_id))
            }
        for asset in completed:
            if image_repair and asset.platform not in image_repair["outputs"].get(asset.output_type, []):
                continue
            await store.add_asset(
                job_id=job_id,
                tenant_id=tenant_id,
                sku_id=asset.sku_id,
                output_type=asset.output_type,
                model_used=asset.model_used,
                status=AssetStatus.success,
                file_path=asset.file_path,
                platform=asset.platform,
            )
        for asset in failed:
            if image_repair and asset.platform not in image_repair["outputs"].get(asset.output_type, []):
                continue
            previous = persisted.get((asset.output_type, asset.platform), {})
            if previous.get("status") == AssetStatus.failed and previous.get("error_msg") == asset.error and previous.get("file_path") == asset.file_path:
                continue
            await store.add_asset(
                job_id=job_id,
                tenant_id=tenant_id,
                sku_id=asset.sku_id,
                output_type=asset.output_type,
                model_used=asset.model_used,
                status=AssetStatus.failed,
                file_path=asset.file_path,
                platform=asset.platform,
                error_msg=asset.error or "unknown",
            )

        if repair_id is not None:
            progress = await store.complete_image_repair(job_id, sku_id, repair_id)
        else:
            progress = await store.complete_job_item(
                job_id,
                sku_id,
                completed_assets=len(completed),
                failed_assets=len(failed),
                error_msg=failed[0].error if failed else None,
            )
        return {"job_id": job_id, "sku_id": sku_id, "status": progress["status"]}

    try:
        return _run_async(_run())
    except Exception as exc:
        _task_logger.exception("SKU failed job_id=%s sku=%s: %s", job_id, sku_id, exc)
        error_message = str(exc)
        retry_in = settings.celery_retry_backoff * (2 ** self.request.retries)

        async def _record_retry(final: bool):
            store = await _get_store()
            if final and repair_id is not None:
                await store.complete_image_repair(job_id, sku_id, repair_id, error_msg=error_message)
            elif final:
                await store.complete_job_item(
                    job_id,
                    sku_id,
                    completed_assets=0,
                    failed_assets=1,
                    error_msg=error_message,
                )
            else:
                await store.mark_job_item_retrying(job_id, sku_id, error_message, repair_id=repair_id)
                await store.refresh_job_progress(job_id)

        final = self.request.retries >= settings.celery_max_retries
        try:
            if started:
                _run_async(_record_retry(final))
        except Exception:
            _task_logger.exception("Failed to persist retry state job_id=%s sku=%s", job_id, sku_id)
        if not final:
            raise self.retry(exc=exc, countdown=retry_in)
        raise


@celery_app.task(
    bind=True, name="mediaforge.orchestrator.tasks.process_amazon_research",
    acks_late=True, reject_on_worker_lost=True, soft_time_limit=470, time_limit=500,
)
def process_amazon_research(self: Task, run_id: str, attempt: int) -> None:
    from uuid import UUID

    from mediaforge.orchestrator.amazon_research import process_research

    if _run_async(process_research(UUID(run_id), attempt)):
        # 工作进程异常退出时，Celery 可能在数据库租约到期前先投递同一个任务。
        raise self.retry(countdown=125, max_retries=4)

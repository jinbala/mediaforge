import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from threading import Lock

from loguru import logger
from redis.asyncio import Redis
from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from mediaforge.db.tables import AssetReviewTable, AssetStatus, AssetTable, AuditLogTable, JobItemTable, JobTable
from mediaforge.models.job import BatchSubmitPayload, SkuInput, generation_slots

_local_executions: set[int] = set()
_local_guard = Lock()


def _as_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(value)


def current_asset_results(assets: list[dict]) -> list[dict]:
    """Pick the newest result per output, keeping a successful attempt if there is one."""
    results = {}
    for asset in sorted(assets, key=lambda row: (row["created_at"], str(row["asset_id"]))):
        if asset["status"] not in (AssetStatus.success, AssetStatus.failed):
            continue
        if asset.get("review_decision") == "revise" and asset["status"] == AssetStatus.success:
            asset = {**asset, "status": AssetStatus.failed, "error_msg": "人工审图要求修改"}
        key = (asset["sku_id"], asset["output_type"], asset["platform"])
        previous = results.get(key)
        if previous is None or previous["status"] != AssetStatus.success or asset["status"] == AssetStatus.success:
            results[key] = asset
    return list(results.values())


def _reviewed_assets():
    assets, reviews = AssetTable.__table__, AssetReviewTable.__table__
    return select(assets, reviews.c.decision.label("review_decision"), reviews.c.final.label("review_final")).select_from(
        assets.outerjoin(reviews, reviews.c.asset_id == assets.c.asset_id)
    )


class IdempotencyConflict(ValueError):
    pass


class JobStore:
    def __init__(self, engine: AsyncEngine, redis: Redis):
        self.engine = engine
        self.redis = redis

    @asynccontextmanager
    async def execution_lock(self, job_id: str, sku_id: str):
        """One live worker or reconciler per SKU. PostgreSQL releases the lock on disconnect."""
        key = int.from_bytes(uuid.uuid5(uuid.NAMESPACE_URL, f"mediaforge:{job_id}:{sku_id}").bytes[:8], "big", signed=True)
        if self.engine.dialect.name == "postgresql":
            async with self.engine.begin() as conn:
                yield bool(await conn.scalar(select(func.pg_try_advisory_xact_lock(key))))
            return
        with _local_guard:
            acquired = key not in _local_executions
            if acquired:
                _local_executions.add(key)
        try:
            yield acquired
        finally:
            if acquired:
                with _local_guard:
                    _local_executions.remove(key)

    async def recover_interrupted_items(self, stale_before: datetime) -> int:
        item, job, assets = JobItemTable.__table__, JobTable.__table__, AssetTable.__table__
        stale = (item.c.status.in_(("running", "repair_running")), item.c.updated_at < stale_before)
        async with self.engine.connect() as conn:
            candidates = (await conn.execute(select(item.c.job_id, item.c.sku_id).where(*stale))).all()
        recovered = 0
        for job_uuid, sku_id in candidates:
            job_id = str(job_uuid)
            async with self.execution_lock(job_id, sku_id) as acquired:
                if not acquired:
                    continue
                async with self.engine.begin() as conn:
                    parent = (await conn.execute(select(job).where(job.c.job_id == job_uuid).with_for_update())).mappings().one_or_none()
                    match = (item.c.job_id == job_uuid, item.c.sku_id == sku_id)
                    row = (await conn.execute(select(item).where(*match, *stale).with_for_update())).mappings().first()
                    if not row or not parent:
                        continue
                    sku = next((s for s in (parent["input_data"] or {}).get("skus", []) if s["sku_id"] == sku_id), {})
                    plan = set(generation_slots(sku.get("target_platforms", []), sku.get("output_types", []), sku.get("skipped_image_slots")))
                    results = current_asset_results(list((await conn.execute(
                        _reviewed_assets().where(assets.c.job_id == job_uuid, assets.c.sku_id == sku_id)
                    )).mappings()))
                    present = {(a["output_type"], a["platform"]) for a in results}
                    missing = plan - present
                    message = "工作进程中断，未确认图位的生成结果。请核对后按图位补生成。"
                    if missing:
                        await conn.execute(assets.insert(), [
                            dict(job_id=job_uuid, tenant_id=parent["tenant_id"], sku_id=sku_id,
                                 output_type=output, platform=platform, status=AssetStatus.failed,
                                 model_used=(parent["input_data"] or {}).get("image_model") or "unknown", error_msg=message)
                            for output, platform in sorted(missing)
                        ])
                    successes = sum(a["status"] == AssetStatus.success for a in results)
                    failures = len(results) - successes + len(missing)
                    if not results and not missing:
                        failures = 1  # A historical SKU may have no reconstructible plan.
                    status = "done" if not failures else ("partial_fail" if successes else "failed")
                    await conn.execute(update(item).where(*match).values(status=status, completed_assets=successes,
                        failed_assets=failures, error_msg=message if failures else None, updated_at=datetime.now(timezone.utc)))
                    repair_id = (row["generation_context"] or {}).get("manual_repair_id")
                    if row["status"] == "repair_running" and repair_id:
                        await self._record_repair_outcome(conn, job_id, sku_id, repair_id,
                            "task_repair_remaining" if failures else "task_repair_completed",
                            completed_assets=successes, failed_assets=failures)
                await self.refresh_job_progress(job_id)
                recovered += 1
        # Worker loss can also occur after the SKU commit and before updating its parent.
        unfinished = select(item.c.job_id).where(item.c.job_id == job.c.job_id,
            item.c.status.not_in(("done", "failed", "partial_fail", "cancelled"))).exists()
        has_items = select(item.c.job_id).where(item.c.job_id == job.c.job_id).exists()
        async with self.engine.connect() as conn:
            parents = (await conn.scalars(select(job.c.job_id).where(job.c.status == "running", has_items, ~unfinished))).all()
        for job_uuid in parents:
            await self.refresh_job_progress(str(job_uuid))
        return recovered

    async def create_job(self, tenant_id: str, payload: BatchSubmitPayload) -> str:
        job_id = uuid.uuid4()
        async with self.engine.begin() as conn:
            await conn.execute(
                JobTable.__table__.insert().values(
                    job_id=job_id,
                    tenant_id=_as_uuid(tenant_id),
                    status="pending",
                    total_skus=payload.total_skus,
                    input_data=payload.model_dump(mode="json"),
                    created_at=datetime.now(timezone.utc),
                )
            )
            await conn.execute(
                JobItemTable.__table__.insert(),
                [
                    {
                        "job_id": job_id,
                        "sku_id": sku.sku_id,
                        "status": "pending",
                        "updated_at": datetime.now(timezone.utc),
                    }
                    for sku in payload.skus
                ],
            )
        return str(job_id)

    async def create_job_idempotent(
        self,
        tenant_id: str,
        payload: BatchSubmitPayload,
        *,
        idempotency_key: str,
        created_by: str | None = None,
        source: str = "agent",
    ) -> tuple[str, bool]:
        """Create one job once; return (job_id, was_created)."""
        tenant_uuid = _as_uuid(tenant_id)
        job_id = uuid.uuid4()
        now = datetime.now(timezone.utc)
        async with self.engine.begin() as conn:
            inserted = (
                await conn.execute(
                    pg_insert(JobTable.__table__)
                    .values(
                        job_id=job_id,
                        tenant_id=tenant_uuid,
                        created_by=_as_uuid(created_by) if created_by else None,
                        source=source,
                        idempotency_key=idempotency_key,
                        status="pending",
                        total_skus=payload.total_skus,
                        input_data=payload.model_dump(mode="json"),
                        created_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=["tenant_id", "idempotency_key"],
                        index_where=JobTable.__table__.c.idempotency_key.isnot(None),
                    )
                    .returning(JobTable.__table__.c.job_id)
                )
            ).scalar_one_or_none()
            if inserted is None:
                existing = (
                    await conn.execute(
                        select(JobTable.__table__.c.job_id, JobTable.__table__.c.input_data).where(
                            JobTable.__table__.c.tenant_id == tenant_uuid,
                            JobTable.__table__.c.idempotency_key == idempotency_key,
                        )
                    )
                ).one()
                if source == "batch" and BatchSubmitPayload.model_validate(existing.input_data) != payload:
                    raise IdempotencyConflict("提交标识已经绑定另一份配置，请查看原任务回执")
                return str(existing.job_id), False
            await conn.execute(
                JobItemTable.__table__.insert(),
                [
                    {
                        "job_id": job_id,
                        "sku_id": sku.sku_id,
                        "status": "pending",
                        "updated_at": now,
                    }
                    for sku in payload.skus
                ],
            )
        return str(job_id), True

    async def get_job_by_idempotency(self, tenant_id: str, idempotency_key: str) -> dict | None:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    select(JobTable.__table__).where(
                        JobTable.__table__.c.tenant_id == _as_uuid(tenant_id),
                        JobTable.__table__.c.idempotency_key == idempotency_key,
                    )
                )
            ).mappings().first()
            return dict(row) if row else None

    async def get_job(self, job_id: str) -> dict:
        async with self.engine.connect() as conn:
            result = await conn.execute(
                select(JobTable.__table__).where(JobTable.__table__.c.job_id == _as_uuid(job_id))
            )
            row = result.mappings().first()
            if row is None:
                raise ValueError(f"Job {job_id} not found")
            return dict(row)

    async def list_jobs_for_tenant(
        self, tenant_id: str, limit: int = 50, *, include_input_data: bool = False,
        offset: int = 0, sku: str | None = None, status: str | None = None,
        platform: str | None = None, since: datetime | None = None, until: datetime | None = None,
    ) -> list[dict]:
        table = JobTable.__table__
        columns = [
            table.c.job_id, table.c.status, table.c.total_skus, table.c.done_skus, table.c.created_at,
        ]
        if include_input_data:
            columns.append(table.c.input_data)
        async with self.engine.connect() as conn:
            conditions = [table.c.tenant_id == _as_uuid(tenant_id)]
            if sku:
                item = JobItemTable.__table__
                conditions.append(select(item.c.sku_id).where(
                    item.c.job_id == table.c.job_id, item.c.sku_id.icontains(sku, autoescape=True)
                ).exists())
            if status:
                conditions.append(table.c.status == status)
            if platform and conn.dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import JSONB

                conditions.append(table.c.input_data.cast(JSONB).contains({"skus": [{"target_platforms": [platform]}]}))
            if platform and conn.dialect.name == "sqlite":
                skus = func.json_each(table.c.input_data, "$.skus").table_valued("value", joins_implicitly=True)
                platforms = func.json_each(skus.c.value, "$.target_platforms").table_valued("value", joins_implicitly=True)
                conditions.append(select(platforms.c.value).select_from(skus, platforms).where(platforms.c.value == platform).exists())
            if since is not None:
                conditions.append(table.c.created_at >= since)
            if until is not None:
                conditions.append(table.c.created_at < until)
            result = await conn.execute(
                select(*columns)
                .where(*conditions)
                .order_by(table.c.created_at.desc(), table.c.job_id.desc())
                .limit(limit)
                .offset(offset)
            )
            return [dict(row) for row in result.mappings().all()]

    async def start_job(self, job_id: str) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(
                update(JobTable.__table__)
                .where(JobTable.__table__.c.job_id == _as_uuid(job_id), JobTable.__table__.c.status == "pending")
                .values(status="running", started_at=datetime.now(timezone.utc))
            )
            await conn.commit()

    async def list_undispatched_jobs(self, stale_before: datetime, limit: int = 25) -> list[dict]:
        job = JobTable.__table__
        item = JobItemTable.__table__
        pending = select(item.c.job_id).where(
            item.c.job_id == job.c.job_id, item.c.updated_at < stale_before,
            item.c.status.in_(("pending", "dispatching", "dispatch_unknown")),
        ).exists()
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(job).where(job.c.status.in_(("running", "pending")), job.c.control_state == "active", pending)
                .order_by(job.c.created_at).limit(limit)
            )
            return [dict(row) for row in rows.mappings()]

    async def claim_dispatch(
        self, job_id: str, sku_id: str, stale_before: datetime,
    ) -> tuple[datetime, dict | None] | None:
        item = JobItemTable.__table__
        now = datetime.now(timezone.utc)
        async with self.engine.begin() as conn:
            job = JobTable.__table__
            control = await conn.scalar(select(job.c.control_state).where(job.c.job_id == _as_uuid(job_id)).with_for_update())
            if control != "active":
                return None
            result = await conn.execute(
                update(item).where(
                    item.c.job_id == _as_uuid(job_id), item.c.sku_id == sku_id,
                    or_(
                        item.c.status == "pending",
                        (item.c.status.in_(("dispatching", "dispatch_unknown"))) & (item.c.updated_at < stale_before),
                    ),
                ).values(status="dispatching", updated_at=now).returning(item.c.generation_context)
            )
            claimed = result.first()
        return (now, (claimed[0] or {}).get("repair_request")) if claimed else None

    async def control_job(self, job_id: str, tenant_id: str, action: str, *, actor_id: uuid.UUID | None = None) -> dict:
        job = JobTable.__table__
        item = JobItemTable.__table__
        job_uuid = _as_uuid(job_id)
        waiting = ("pending", "dispatching", "dispatch_unknown", "queued", "retrying", "repair_pending", "repair_retrying")
        target, statuses = {
            "pause": ("paused", waiting),
            "resume": ("pending", ("paused",)),
            "cancel": ("cancelled", (*waiting, "paused")),
        }[action]
        async with self.engine.begin() as conn:
            row = (await conn.execute(select(job).where(
                job.c.job_id == job_uuid, job.c.tenant_id == _as_uuid(tenant_id),
            ).with_for_update())).mappings().one_or_none()
            if not row:
                raise LookupError("任务不存在")
            current = row["control_state"]
            next_state = "active" if action == "resume" else target
            if current == next_state:
                return {"control_state": current, "affected_skus": 0, "input_data": row["input_data"]}
            if current == "cancelled" or row["status"] not in ("pending", "running"):
                raise ValueError("任务已结束或取消，请刷新任务状态")
            changed = await conn.execute(update(item).where(
                item.c.job_id == job_uuid, item.c.status.in_(statuses),
            ).values(status=target, updated_at=datetime.now(timezone.utc), error_msg=None))
            await conn.execute(update(job).where(job.c.job_id == job_uuid).values(control_state=next_state))
            if actor_id:
                await conn.execute(AuditLogTable.__table__.insert().values(
                    tenant_id=row["tenant_id"], user_id=actor_id, action=f"task_{action}",
                    metadata={"job_id": job_id, "affected_skus": changed.rowcount},
                ))
            result = {"control_state": next_state, "affected_skus": changed.rowcount, "input_data": row["input_data"]}
        await self.refresh_job_progress(job_id)
        return result

    async def record_dispatch(self, job_id: str, sku_id: str, claim: datetime, *, acknowledged: bool) -> None:
        item = JobItemTable.__table__
        async with self.engine.begin() as conn:
            await conn.execute(
                update(item).where(
                    item.c.job_id == _as_uuid(job_id), item.c.sku_id == sku_id,
                    item.c.status == "dispatching", item.c.updated_at == claim,
                ).values(
                    status="queued" if acknowledged else "dispatch_unknown",
                    error_msg=None if acknowledged else "队列回执待核实",
                    updated_at=datetime.now(timezone.utc),
                )
            )

    async def start_job_item(self, job_id: str, sku_id: str, *, repair_id: str | None = None) -> bool:
        """Mark one SKU running. Terminal items are idempotently skipped."""
        table = JobItemTable.__table__
        statuses = ("pending", "dispatching", "dispatch_unknown", "queued", "retrying")
        if repair_id:
            statuses = ("repair_pending", "repair_retrying", "pending", "queued", "dispatching", "dispatch_unknown")
        statement = update(table).where(
            table.c.job_id == _as_uuid(job_id),
            table.c.sku_id == sku_id,
            table.c.status.in_(statuses),
        )
        if repair_id:
            statement = statement.where(table.c.generation_context["manual_repair_id"].as_string() == repair_id)
        else:
            statement = statement.where(table.c.generation_context["manual_repair_id"].as_string().is_(None))
        async with self.engine.begin() as conn:
            job = JobTable.__table__
            control = await conn.scalar(select(job.c.control_state).where(job.c.job_id == _as_uuid(job_id)).with_for_update())
            if control != "active":
                return False
            result = await conn.execute(
                statement.values(
                    status="repair_running" if repair_id else "running",
                    error_msg=None,
                    updated_at=datetime.now(timezone.utc),
                )
            )
        return bool(result.rowcount)

    async def reserve_image_repair(
        self, job_id: str, tenant_id: str, asset_ids: set[uuid.UUID], skus: dict[str, SkuInput], repair_id: str,
        *, actor_id: uuid.UUID | None = None, instruction: str = "",
    ) -> dict[str, list[dict]]:
        job = JobTable.__table__
        item = JobItemTable.__table__
        asset = AssetTable.__table__
        job_uuid = _as_uuid(job_id)
        async with self.engine.begin() as conn:
            original = (
                await conn.execute(select(job).where(
                    job.c.job_id == job_uuid, job.c.tenant_id == _as_uuid(tenant_id),
                ).with_for_update())
            ).mappings().one()
            if original["status"] not in ("done", "partial_fail", "failed") or original["control_state"] != "active" or original["source"] == "demo":
                raise ValueError("任务状态已更新，请刷新页面后查看")
            legacy_running = (await conn.execute(select(job.c.job_id).where(
                job.c.tenant_id == original["tenant_id"],
                job.c.source == "retry",
                job.c.idempotency_key == f"retry:{job_id}",
                job.c.status.in_(("pending", "running")),
            ))).scalar_one_or_none()
            if legacy_running:
                raise ValueError("已有重试正在运行，请先查看重试进度")
            latest = current_asset_results(list((await conn.execute(
                _reviewed_assets().where(asset.c.job_id == job_uuid)
            )).mappings()))
            selected = [
                row for row in latest
                if row["status"] == AssetStatus.failed
                and row["asset_id"] in asset_ids
                and row["sku_id"] in skus
                and row["platform"]
                and row["output_type"] in skus[row["sku_id"]].output_types
                and row["platform"].split(":", 1)[0] in skus[row["sku_id"]].target_platforms
            ]
            if len(selected) != len(asset_ids):
                raise ValueError("所选图片状态已更新，请刷新后重新选择")
            by_sku: dict[str, list[dict]] = {}
            for row in selected:
                by_sku.setdefault(row["sku_id"], []).append(row)
            items = (await conn.execute(select(item).where(
                item.c.job_id == job_uuid,
                item.c.sku_id.in_(by_sku),
                item.c.status.in_(("done", "partial_fail", "failed")),
            ).with_for_update())).mappings().all()
            if len(items) != len(by_sku):
                raise ValueError("所选图片所属商品状态已更新，请刷新后重试")
            now = datetime.now(timezone.utc)
            for row in items:
                outputs: dict[str, list[str]] = {}
                for selected_asset in by_sku[row["sku_id"]]:
                    outputs.setdefault(selected_asset["output_type"], []).append(selected_asset["platform"])
                request = {"id": repair_id, "outputs": outputs, "instruction": instruction}
                context = row["generation_context"] or {}
                history = list(context.get("repair_history") or [])
                previous = context.get("repair_request")
                if previous and not any(entry["id"] == previous["id"] for entry in history):
                    history.append({"instruction": "", **previous})
                history.append({**request, "requested_at": now.isoformat()})
                await conn.execute(update(item).where(
                    item.c.job_id == job_uuid, item.c.sku_id == row["sku_id"],
                ).values(
                    status="repair_pending",
                    generation_context={
                        **context,
                        "manual_repair_id": repair_id,
                        "repair_request": request,
                        "repair_history": history,
                    },
                    updated_at=now,
                ))
            await conn.execute(update(job).where(job.c.job_id == job_uuid).values(
                status="running", done_skus=original["done_skus"] - len(items), finished_at=None,
            ))
            if actor_id:
                await conn.execute(AuditLogTable.__table__.insert().values(
                    tenant_id=original["tenant_id"], user_id=actor_id, action="task_repair_requested",
                    metadata={
                        "job_id": job_id, "repair_id": repair_id, "skus": sorted(by_sku),
                        "assets": sorted(map(str, asset_ids)),
                    },
                ))
        return by_sku

    @staticmethod
    async def _record_repair_outcome(
        conn, job_id: str, sku_id: str, repair_id: str, action: str, *, completed_assets: int, failed_assets: int,
    ) -> None:
        job = JobTable.__table__
        await conn.execute(AuditLogTable.__table__.insert().values(
            tenant_id=select(job.c.tenant_id).where(job.c.job_id == _as_uuid(job_id)).scalar_subquery(),
            action=action,
            success=int(action == "task_repair_completed"),
            metadata={
                "job_id": job_id, "sku_id": sku_id, "repair_id": repair_id,
                "completed_assets": completed_assets, "failed_assets": failed_assets,
            },
        ))

    async def fail_unqueued_image_repair(self, job_id: str, sku_id: str, repair_id: str) -> None:
        item = JobItemTable.__table__
        async with self.engine.begin() as conn:
            result = await conn.execute(update(item).where(
                item.c.job_id == _as_uuid(job_id),
                item.c.sku_id == sku_id,
                item.c.status == "repair_pending",
                item.c.generation_context["manual_repair_id"].as_string() == repair_id,
            ).values(
                status=case((item.c.failed_assets == 0, "done"), (item.c.completed_assets > 0, "partial_fail"), else_="failed"),
                error_msg="补生成队列暂时不可用，请重试",
                updated_at=datetime.now(timezone.utc),
            ).returning(item.c.completed_assets, item.c.failed_assets))
            counts = result.mappings().one_or_none()
            if counts is not None:
                await self._record_repair_outcome(conn, job_id, sku_id, repair_id, "task_repair_queue_failed", **counts)
        if counts is not None:
            await self.refresh_job_progress(job_id)

    async def complete_image_repair(
        self, job_id: str, sku_id: str, repair_id: str, *, error_msg: str | None = None,
    ) -> dict:
        results = current_asset_results(await self.get_assets_for_job(job_id, sku_id=sku_id))
        failed = [row for row in results if row["status"] == AssetStatus.failed]
        return await self.complete_job_item(
            job_id,
            sku_id,
            completed_assets=len(results) - len(failed),
            failed_assets=len(failed),
            error_msg=(error_msg or failed[0]["error_msg"]) if failed else None,
            repair_id=repair_id,
        )

    async def fail_unqueued_job_item(self, job_id: str, sku_id: str) -> None:
        """Record a publish failure if the worker has not already started the SKU."""
        table = JobItemTable.__table__
        async with self.engine.begin() as conn:
            result = await conn.execute(
                update(table)
                .where(
                    table.c.job_id == _as_uuid(job_id),
                    table.c.sku_id == sku_id,
                    table.c.status == "pending",
                )
                .values(
                    status="failed",
                    failed_assets=1,
                    error_msg="任务队列暂时不可用，请重试",
                    updated_at=datetime.now(timezone.utc),
                )
            )
        if result.rowcount:
            await self.refresh_job_progress(job_id)

    async def complete_job_item(
        self,
        job_id: str,
        sku_id: str,
        *,
        completed_assets: int,
        failed_assets: int,
        error_msg: str | None = None,
        repair_id: str | None = None,
    ) -> dict:
        if failed_assets == 0:
            status = "done"
        elif completed_assets == 0:
            status = "failed"
        else:
            status = "partial_fail"
        table = JobItemTable.__table__
        statement = update(table).where(table.c.job_id == _as_uuid(job_id), table.c.sku_id == sku_id)
        if repair_id is not None:
            statement = statement.where(
                table.c.status.in_(("repair_running", "repair_retrying")),
                table.c.generation_context["manual_repair_id"].as_string() == repair_id,
            )
        async with self.engine.begin() as conn:
            result = await conn.execute(statement.values(
                status=status,
                completed_assets=completed_assets,
                failed_assets=failed_assets,
                error_msg=error_msg,
                updated_at=datetime.now(timezone.utc),
            ))
            if repair_id is not None and result.rowcount:
                await self._record_repair_outcome(
                    conn, job_id, sku_id, repair_id,
                    "task_repair_remaining" if failed_assets else "task_repair_completed",
                    completed_assets=completed_assets, failed_assets=failed_assets,
                )
        return await self.refresh_job_progress(job_id)

    async def mark_job_item_retrying(
        self, job_id: str, sku_id: str, error_msg: str, *, repair_id: str | None = None
    ) -> None:
        table = JobItemTable.__table__
        async with self.engine.begin() as conn:
            job = JobTable.__table__
            control = await conn.scalar(select(job.c.control_state).where(job.c.job_id == _as_uuid(job_id)).with_for_update())
            retry_status = "repair_retrying" if repair_id else "retrying"
            match = table.c.generation_context["manual_repair_id"].as_string()
            await conn.execute(
                update(table)
                .where(table.c.job_id == _as_uuid(job_id), table.c.sku_id == sku_id,
                       table.c.status == ("repair_running" if repair_id else "running"),
                       match == repair_id if repair_id else match.is_(None))
                .values(
                    status=retry_status if control == "active" else control,
                    error_msg=error_msg,
                    updated_at=datetime.now(timezone.utc),
                )
            )

    async def save_job_item_context(
        self, job_id: str, sku_id: str, generation_context: dict
    ) -> None:
        table = JobItemTable.__table__
        match = (table.c.job_id == _as_uuid(job_id), table.c.sku_id == sku_id)
        async with self.engine.begin() as conn:
            stored = await conn.scalar(
                select(table.c.generation_context).where(*match).with_for_update()
            ) or {}
            repair_context = {
                key: stored[key]
                for key in ("manual_repair_id", "repair_request", "repair_history")
                if key in stored
            }
            await conn.execute(
                update(table)
                .where(*match)
                .values(
                    generation_context={**generation_context, **repair_context},
                    updated_at=datetime.now(timezone.utc),
                )
            )

    async def get_job_items(self, job_id: str) -> list[dict]:
        table = JobItemTable.__table__
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(table).where(table.c.job_id == _as_uuid(job_id))
            )
            return [dict(row) for row in rows.mappings().all()]

    async def refresh_job_progress(self, job_id: str) -> dict:
        item = JobItemTable.__table__
        job = JobTable.__table__
        job_uuid = _as_uuid(job_id)
        terminal = ["done", "partial_fail", "failed", "cancelled"]
        async with self.engine.begin() as conn:
            await conn.execute(
                select(job.c.job_id).where(job.c.job_id == job_uuid).with_for_update()
            )
            counts = (
                await conn.execute(
                    select(
                        func.count().label("total_skus"),
                        func.count().filter(item.c.status.in_(terminal)).label("done_skus"),
                        func.count().filter(item.c.status == "failed").label("failed_skus"),
                        func.count().filter(item.c.status == "partial_fail").label("partial_skus"),
                        func.coalesce(func.sum(item.c.completed_assets), 0).label("completed_assets"),
                        func.coalesce(func.sum(item.c.failed_assets), 0).label("failed_assets"),
                    ).where(item.c.job_id == job_uuid)
                )
            ).mappings().one()
            total = int(counts["total_skus"])
            done = int(counts["done_skus"])
            if done < total:
                status = "running"
                finished_at = None
            elif int(counts["failed_skus"]) == total:
                status = "failed"
                finished_at = datetime.now(timezone.utc)
            elif int(counts["failed_skus"]) or int(counts["partial_skus"]):
                status = "partial_fail"
                finished_at = datetime.now(timezone.utc)
            else:
                status = "done"
                finished_at = datetime.now(timezone.utc)
            await conn.execute(
                update(job)
                .where(job.c.job_id == job_uuid)
                .values(status=status, done_skus=done, finished_at=finished_at)
            )

        event = {
            "event": "done" if done == total else "progress",
            "job_id": job_id,
            "status": status,
            "done_skus": done,
            "total_skus": total,
            "completed_assets": int(counts["completed_assets"]),
            "failed_assets": int(counts["failed_assets"]),
        }
        try:
            await self.redis.publish(f"job:{job_id}", json.dumps(event))
        except Exception:
            logger.warning("Failed to publish job progress for {}", job_id, exc_info=True)
        return event

    async def add_asset(
        self,
        *,
        job_id: str,
        tenant_id: str,
        sku_id: str,
        output_type: str,
        model_used: str,
        status: AssetStatus,
        file_path: str | None = None,
        platform: str | None = None,
        error_msg: str | None = None,
    ) -> str:
        table = AssetTable.__table__
        platform_match = table.c.platform.is_(None) if platform is None else table.c.platform == platform
        async with self.engine.begin() as conn:
            existing = (
                await conn.execute(
                    select(table.c.asset_id).where(
                        table.c.job_id == _as_uuid(job_id),
                        table.c.sku_id == sku_id,
                        table.c.output_type == output_type,
                        platform_match,
                        table.c.status == AssetStatus.success,
                        table.c.file_path == file_path,
                    ).limit(1)
                )
            ).scalar_one_or_none()
            values = dict(
                    job_id=_as_uuid(job_id),
                    tenant_id=_as_uuid(tenant_id),
                    sku_id=sku_id,
                    output_type=output_type,
                    platform=platform,
                    model_used=model_used,
                    file_path=file_path,
                    status=status,
                    error_msg=error_msg,
                )
            if status == AssetStatus.success and existing:
                return str(existing)
            asset_id = uuid.uuid4()
            values["asset_id"] = asset_id
            await conn.execute(table.insert().values(**values))
        return str(asset_id)

    async def get_assets_for_job(self, job_id: str, *, sku_id: str | None = None) -> list[dict]:
        table = AssetTable.__table__
        statement = _reviewed_assets().where(table.c.job_id == _as_uuid(job_id)).order_by(
            table.c.created_at, table.c.asset_id
        )
        if sku_id is not None:
            statement = statement.where(table.c.sku_id == sku_id)
        async with self.engine.connect() as conn:
            result = await conn.execute(statement)
            return [dict(row) for row in result.mappings().all()]

    async def get_asset(
        self, job_id: str, sku_id: str, output_type: str, platform: str | None
    ) -> dict | None:
        table = AssetTable.__table__
        platform_match = table.c.platform.is_(None) if platform is None else table.c.platform == platform
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    _reviewed_assets().where(
                        table.c.job_id == _as_uuid(job_id),
                        table.c.sku_id == sku_id,
                        table.c.output_type == output_type,
                        platform_match,
                        table.c.status == AssetStatus.success,
                        AssetReviewTable.decision.is_distinct_from("revise"),
                    ).order_by(AssetReviewTable.final.desc().nulls_last(), table.c.created_at.desc(), table.c.asset_id.desc()).limit(1)
                )
            ).mappings().first()
        return dict(row) if row else None

    async def finalize_job(self, job_id: str, success: int, failed: int) -> str:
        status = "done" if failed == 0 else ("failed" if success == 0 else "partial_fail")
        async with self.engine.connect() as conn:
            await conn.execute(
                update(JobTable.__table__)
                .where(JobTable.__table__.c.job_id == _as_uuid(job_id))
                .values(
                    status=status,
                    done_skus=success,
                    finished_at=datetime.now(timezone.utc),
                )
            )
            await conn.commit()
        event = {
            "event": "done",
            "job_id": job_id,
            "status": status,
            "success": success,
            "failed": failed,
        }
        try:
            await self.redis.publish(f"job:{job_id}", json.dumps(event))
        except Exception:
            logger.warning("Failed to publish job completion event for {}", job_id, exc_info=True)
        return status

    async def delete_job(self, job_id: str) -> int:
        """Delete a job and all its assets. Returns number of jobs deleted (0 or 1)."""
        job_uuid = _as_uuid(job_id)
        async with self.engine.begin() as conn:
            await conn.execute(
                delete(AssetTable.__table__).where(AssetTable.__table__.c.job_id == job_uuid)
            )
            await conn.execute(delete(JobItemTable.__table__).where(JobItemTable.__table__.c.job_id == job_uuid))
            result = await conn.execute(
                delete(JobTable.__table__).where(JobTable.__table__.c.job_id == job_uuid)
            )
        return result.rowcount

    async def delete_failed_jobs(self, tenant_id: str, job_ids: list[uuid.UUID]) -> list[str]:
        job = JobTable.__table__
        asset = AssetTable.__table__
        async with self.engine.begin() as conn:
            selected = list((await conn.execute(
                select(job.c.job_id).where(
                    job.c.tenant_id == _as_uuid(tenant_id), job.c.job_id.in_(job_ids), job.c.status == "failed",
                ).order_by(job.c.job_id).with_for_update()
            )).scalars())
            await conn.execute(delete(asset).where(asset.c.job_id.in_(selected)))
            await conn.execute(delete(JobItemTable.__table__).where(JobItemTable.__table__.c.job_id.in_(selected)))
            await conn.execute(delete(job).where(job.c.job_id.in_(selected)))
        return [str(job_id) for job_id in selected]

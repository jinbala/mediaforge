import json
from datetime import timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from mediaforge.db.product_catalog import product_scope
from mediaforge.db.tables import (
    AssetStatus,
    AssetTable,
    AuditLogTable,
    JobTable,
    ProductTable,
    RecolorJobTable,
    RecolorOperationTable,
    RecolorVersionTable,
    now_utc,
)
from mediaforge.models.job import OutputType
from mediaforge.models.recolor import RecolorReview, RecolorSelection

jobs = RecolorJobTable.__table__
versions = RecolorVersionTable.__table__
operations = RecolorOperationTable.__table__
products = ProductTable.__table__
assets = AssetTable.__table__
source_jobs = JobTable.__table__
audit = AuditLogTable.__table__
ACTIVE = {"queued", "running"}
LEASE = timedelta(minutes=15)


class RecolorError(Exception):
    def __init__(self, status: int, detail: str | dict):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def request_hash(data: dict) -> str:
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def check_replay(record, digest: str) -> None:
    if record["request_hash"] != digest:
        raise RecolorError(409, "此幂等键已用于不同请求")


def selected_pairs(snapshot: dict, selection: RecolorSelection) -> list[tuple[str, str]]:
    colors = [color["id"] for color in snapshot["colors"]]
    slots = [slot["id"] for slot in snapshot["slots"]]
    if set(selection.color_ids) - set(colors) or set(selection.slot_ids) - set(slots):
        raise RecolorError(422, "颜色或图位不属于本任务")
    return [
        (color, slot)
        for color in colors
        for slot in slots
        if (not selection.color_ids or color in selection.color_ids)
        and (not selection.slot_ids or slot in selection.slot_ids)
    ]


def matching(rows, kind, color_id, slot_id):
    return [
        r for r in rows if (r["kind"], r["color_id"], r["slot_id"]) == (kind, color_id, slot_id)
    ]


def approved_trial(snapshot, rows, color_id):
    trials = matching(rows, "trial", color_id, snapshot["trial_slot_id"])
    latest = trials[-1] if trials else None
    if (
        latest
        and latest["status"] == "ready"
        and (latest["review"] or {}).get("decision") == "approved"
    ):
        return latest
    return None


def delivery_selection(snapshot, rows, selection):
    final = []
    missing = []
    for color, slot in selected_pairs(snapshot, selection):
        photo = next(
            (r for r in matching(rows, "photo", color, slot) if r["is_final"] and r["file_key"]),
            None,
        )
        if photo:
            final.append(photo)
            continue
        trial = approved_trial(snapshot, rows, color)
        picked = next(
            (
                r
                for r in rows
                if (
                    r["kind"] in ("image", "trial")
                    and r["color_id"] == color
                    and r["slot_id"] == slot
                    and trial
                    and (
                        (r["kind"] == "trial" and r["id"] == trial["id"])
                        or (r["kind"] == "image" and r["trial_version_id"] == trial["id"])
                    )
                    and r["is_final"]
                    and r["status"] == "ready"
                    and r["file_key"]
                    and (r["review"] or {}).get("decision") == "approved"
                )
            ),
            None,
        )
        if picked:
            final.append(picked)
        else:
            missing.append(
                {
                    "color_id": color,
                    "slot_id": slot,
                    "color": next(
                        item["name"] for item in snapshot["colors"] if item["id"] == color
                    ),
                    "slot": next(item["name"] for item in snapshot["slots"] if item["id"] == slot),
                    "reason": "no_final" if trial else "trial_not_approved",
                }
            )
    return final, missing


class RecolorStore:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def submission(self, tenant_id: UUID, key: str, digest: str):
        async with self.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(jobs).where(
                            jobs.c.tenant_id == tenant_id,
                            jobs.c.submission_key == key,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row:
            check_replay(row, digest)
        return row

    async def create(self, *, job_id, tenant_id, user_id, key, digest, snapshot):
        try:
            async with self.engine.begin() as conn:
                job = (
                    (
                        await conn.execute(
                            jobs.insert()
                            .values(
                                id=job_id,
                                tenant_id=tenant_id,
                                created_by=user_id,
                                submission_key=key,
                                request_hash=digest,
                                snapshot=snapshot,
                            )
                            .returning(jobs)
                        )
                    )
                    .mappings()
                    .one()
                )
                for color in snapshot["colors"]:
                    for slot_id, file_url in color["slot_photos"].items():
                        await conn.execute(
                            versions.insert().values(
                                id=uuid4(),
                                job_id=job_id,
                                kind="photo",
                                color_id=color["id"],
                                slot_id=slot_id,
                                version=1,
                                requested_by=user_id,
                                instruction="",
                                status="ready",
                                file_key=file_url.removeprefix("/api/v1/files/"),
                                review={
                                    "decision": "approved",
                                    "reasons": [],
                                    "note": "用户指定目标色实拍",
                                    "final": True,
                                    "reviewer_id": str(user_id),
                                    "reviewed_at": now_utc().isoformat(),
                                },
                                is_final=True,
                            )
                        )
                return job
        except IntegrityError:
            if row := await self.submission(tenant_id, key, digest):
                return row
            raise

    async def source_product(self, tenant_id, document_id):
        async with self.engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(products).where(
                            product_scope("private", tenant_id),
                            products.c.document_id == document_id,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise RecolorError(404, "找不到可访问的来源商品")
        return row

    async def source_assets(self, tenant_id, asset_ids, *, source_job_id=None):
        if len(set(asset_ids)) != len(asset_ids):
            raise RecolorError(422, "来源底图不得重复")
        query = (
            select(assets)
            .join(source_jobs, source_jobs.c.job_id == assets.c.job_id)
            .where(
                assets.c.asset_id.in_(asset_ids),
                assets.c.tenant_id == tenant_id,
                source_jobs.c.tenant_id == tenant_id,
                source_jobs.c.source != "demo",
                assets.c.status == AssetStatus.success,
                assets.c.output_type.in_([kind.value for kind in OutputType]),
                assets.c.file_path.is_not(None),
            )
        )
        if source_job_id is not None:
            query = query.where(assets.c.job_id == source_job_id)
        async with self.engine.connect() as conn:
            rows = (await conn.execute(query)).mappings().all()
            if len(rows) != len(asset_ids):
                if source_job_id is not None:
                    available_job = await conn.scalar(
                        select(source_jobs.c.job_id).where(
                            source_jobs.c.job_id == source_job_id,
                            source_jobs.c.tenant_id == tenant_id,
                            source_jobs.c.source != "demo",
                        )
                    )
                    if available_job is None:
                        raise RecolorError(404, "找不到可用的来源生成任务")
                raise RecolorError(422, "底图必须是当前工作区来源任务中成功生成的图片")
        if len({row["sku_id"] for row in rows}) != 1:
            raise RecolorError(422, "所有底图必须来自同一 SKU")
        return {row["asset_id"]: row for row in rows}

    async def list_jobs(self, tenant_id, offset, limit):
        async with self.engine.connect() as conn:
            return (
                (
                    await conn.execute(
                        select(jobs)
                        .where(jobs.c.tenant_id == tenant_id)
                        .order_by(
                            jobs.c.created_at.desc(),
                            jobs.c.id.desc(),
                        )
                        .offset(offset)
                        .limit(limit)
                    )
                )
                .mappings()
                .all()
            )

    async def _job(self, conn, tenant_id, job_id, *, lock=False):
        query = select(jobs).where(jobs.c.id == job_id, jobs.c.tenant_id == tenant_id)
        if lock:
            query = query.with_for_update()
        row = (await conn.execute(query)).mappings().one_or_none()
        if row is None:
            raise RecolorError(404, "找不到复色任务")
        return row

    @staticmethod
    async def _versions(conn, job_id):
        return (
            (
                await conn.execute(
                    select(versions)
                    .where(versions.c.job_id == job_id)
                    .order_by(
                        versions.c.version,
                        versions.c.created_at,
                        versions.c.id,
                    )
                )
            )
            .mappings()
            .all()
        )

    async def detail(self, tenant_id, job_id):
        async with self.engine.connect() as conn:
            job = await self._job(conn, tenant_id, job_id)
            return job, await self._versions(conn, job_id)

    async def mutate(self, tenant_id, job_id, user_id, key, action, payload, *, subject=None):
        digest = request_hash({"action": action, "subject": subject, "payload": payload})
        async with self.engine.begin() as conn:
            job = await self._job(conn, tenant_id, job_id, lock=True)
            replay = (
                (
                    await conn.execute(
                        select(operations).where(
                            operations.c.job_id == job_id,
                            operations.c.key == key,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if replay:
                check_replay(replay, digest)
                return replay["result"]
            rows = await self._versions(conn, job_id)
            context = (conn, job, rows, user_id)
            if action in {"trial", "batch", "redo"} and not all(
                slot.get("source_asset_id") for slot in job["snapshot"].get("slots", [])
            ):
                raise RecolorError(409, "旧版复色任务仅保留历史查看，不能继续生成")
            if action == "trial":
                result = await self._queue_trial(*context, subject)
            elif action == "batch":
                result = await self._queue_batch(*context, RecolorSelection.model_validate(payload))
            elif action == "redo":
                result = await self._redo(*context, UUID(subject), payload["instruction"])
            elif action == "review":
                result = await self._review(
                    *context, UUID(subject), RecolorReview.model_validate(payload)
                )
            elif action == "import":
                result = await self._import(conn, job, rows, payload)
            else:
                raise ValueError(f"Unknown recolor action: {action}")
            await conn.execute(
                operations.insert().values(
                    job_id=job_id,
                    key=key,
                    request_hash=digest,
                    result=result,
                )
            )
            await conn.execute(
                audit.insert().values(
                    user_id=user_id,
                    tenant_id=tenant_id,
                    action=f"recolor_{action}",
                    metadata={"job_id": str(job_id), "subject": subject, **result},
                )
            )
        return result

    @staticmethod
    async def _insert(
        conn, job, user_id, kind, color, slot, *, prior=None, trial=None, instruction=""
    ):
        version_id = uuid4()
        await conn.execute(
            versions.insert().values(
                id=version_id,
                job_id=job["id"],
                kind=kind,
                color_id=color,
                slot_id=slot,
                requested_by=user_id,
                version=prior["version"] + 1 if prior else 1,
                status="queued",
                previous_version_id=prior["id"] if prior else None,
                trial_version_id=trial["id"] if trial else None,
                instruction=instruction,
            )
        )
        return str(version_id)

    async def _queue_trial(self, conn, job, rows, user_id, color):
        snapshot = job["snapshot"]
        target = next((item for item in snapshot["colors"] if item["id"] == color), None)
        if not target:
            raise RecolorError(404, "找不到目标颜色")
        slot = snapshot["trial_slot_id"]
        if any(
            r["kind"] == "photo" and r["color_id"] == color and r["slot_id"] == slot for r in rows
        ):
            raise RecolorError(409, "该图位已有目标色实拍，请选择其他角度试色")
        if len(target["slot_photos"]) == len(snapshot["slots"]):
            raise RecolorError(409, "该颜色所有图位均为实拍，无需生成试色")
        if matching(rows, "trial", color, slot):
            raise RecolorError(409, "已存在试色版本；请审核或重做指定版本")
        return {"version_ids": [await self._insert(conn, job, user_id, "trial", color, slot)]}

    async def _queue_batch(self, conn, job, rows, user_id, selection):
        snapshot = job["snapshot"]
        pairs = selected_pairs(snapshot, selection)
        trials = {
            color: approved_trial(snapshot, rows, color)
            for color in dict.fromkeys(color for color, _ in pairs)
        }
        needs_generation, skipped = [], []
        for color, slot in pairs:
            trial = trials[color]
            if matching(rows, "photo", color, slot):
                skipped.append({"color_id": color, "slot_id": slot, "source": "photo"})
            elif trial and trial["slot_id"] == slot and trial["is_final"] and trial["file_key"]:
                skipped.append({"color_id": color, "slot_id": slot, "source": "trial"})
            elif matching(rows, "image", color, slot):
                skipped.append({"color_id": color, "slot_id": slot})
            else:
                needs_generation.append((color, slot))
        blocked = list(dict.fromkeys(color for color, _ in needs_generation if not trials[color]))
        if blocked:
            raise RecolorError(409, {"msg": "所选颜色必须先通过试色审核", "color_ids": blocked})
        queued = [
            await self._insert(conn, job, user_id, "image", color, slot, trial=trials[color])
            for color, slot in needs_generation
        ]
        return {"version_ids": queued, "existing_slots": skipped}

    @staticmethod
    def _find(rows, version_id):
        row = next((r for r in rows if r["id"] == version_id), None)
        if row is None:
            raise RecolorError(404, "找不到该图片版本")
        return row

    async def _redo(self, conn, job, rows, user_id, version_id, instruction):
        prior = self._find(rows, version_id)
        kind, color, slot = prior["kind"], prior["color_id"], prior["slot_id"]
        if matching(rows, kind, color, slot)[-1]["id"] != version_id or prior["status"] in ACTIVE:
            raise RecolorError(409, "只能重做最新且已结束的版本")
        trial = approved_trial(job["snapshot"], rows, color) if kind == "image" else None
        if kind == "image" and not trial:
            raise RecolorError(409, "此颜色尚未通过试色审核")
        return {
            "version_ids": [
                await self._insert(
                    conn,
                    job,
                    user_id,
                    kind,
                    color,
                    slot,
                    prior=prior,
                    trial=trial,
                    instruction=instruction,
                )
            ]
        }

    async def _review(self, conn, job, rows, user_id, version_id, review):
        row = self._find(rows, version_id)
        if row["status"] != "ready" or not row["file_key"]:
            raise RecolorError(409, "尚无可审核的图片")
        kind, color, slot = row["kind"], row["color_id"], row["slot_id"]
        candidates = matching(rows, kind, color, slot)
        if kind == "trial" and candidates[-1]["id"] != version_id:
            raise RecolorError(409, "只能审核最新试色版本")
        trial = approved_trial(job["snapshot"], rows, color) if kind == "image" else None
        if (
            review.final
            and kind == "image"
            and (not trial or trial["id"] != row["trial_version_id"])
        ):
            raise RecolorError(409, "此图不是基于当前通过的试色版本生成")
        if review.final:
            await conn.execute(
                update(versions)
                .where(
                    versions.c.id.in_(
                        [
                            candidate["id"]
                            for candidate in candidates
                            if candidate["is_final"] or candidate["id"] == version_id
                        ],
                    )
                )
                .values(is_final=False)
            )
        now = now_utc()
        data = {
            **review.model_dump(mode="json"),
            "reviewer_id": str(user_id),
            "reviewed_at": now.isoformat(),
        }
        await conn.execute(
            update(versions)
            .where(versions.c.id == version_id)
            .values(
                review=data,
                is_final=review.final,
                updated_at=now,
            )
        )
        return {"version_id": str(version_id), "review": data}

    async def _import(self, conn, job, rows, payload):
        selection = RecolorSelection(color_ids=[payload["color_id"]], slot_ids=payload["slot_ids"])
        final, missing = delivery_selection(job["snapshot"], rows, selection)
        if missing:
            raise RecolorError(409, {"msg": "只有已定稿图片可入库", "missing": missing})
        target = (
            (
                await conn.execute(
                    select(products)
                    .where(
                        product_scope("private", job["tenant_id"]),
                        products.c.document_id == payload["target_product_id"],
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .one_or_none()
        )
        if target is None:
            raise RecolorError(404, "找不到当前工作区的目标商品")
        color = next(
            item["name"] for item in job["snapshot"]["colors"] if item["id"] == payload["color_id"]
        )
        if target["color"].strip().casefold() != color.casefold():
            raise RecolorError(409, "目标商品颜色与定稿颜色不一致")
        urls = [f"/api/v1/files/{row['file_key']}" for row in final]
        gallery = list(dict.fromkeys([*(target["gallery_image_urls"] or []), *urls]))
        old_sources = list(target["gallery_image_sources"] or [])
        sources = list(old_sources)
        known = {item["url"] for item in sources}
        sources.extend(
            {
                "url": url,
                "source": "recolor",
                "job_id": str(job["id"]),
                "version_id": str(row["id"]),
                "color_id": row["color_id"],
                "slot_id": row["slot_id"],
            }
            for row, url in zip(final, urls, strict=True)
            if url not in known
        )
        if gallery != (target["gallery_image_urls"] or []) or sources != old_sources:
            await conn.execute(
                update(products)
                .where(products.c.document_id == target["document_id"])
                .values(
                    gallery_image_urls=gallery,
                    gallery_image_sources=sources,
                    updated_at=now_utc(),
                )
            )
        return {
            "product_id": target["document_id"],
            "version_ids": [str(r["id"]) for r in final],
            "urls": urls,
        }

    async def claim(self, version_id):
        now = now_utc()
        async with self.engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        update(versions)
                        .where(
                            versions.c.id == version_id,
                            versions.c.status == "queued",
                        )
                        .values(status="running", updated_at=now, lease_until=now + LEASE)
                        .returning(versions)
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            job = (
                (await conn.execute(select(jobs).where(jobs.c.id == row["job_id"])))
                .mappings()
                .one()
            )
            trial = None
            if row["kind"] == "image":
                trial = approved_trial(
                    job["snapshot"], await self._versions(conn, job["id"]), row["color_id"]
                )
            return job, row, trial

    async def finish(self, version_id, *, model=None, file_key=None, error=None):
        async with self.engine.begin() as conn:
            await conn.execute(
                update(versions)
                .where(
                    versions.c.id == version_id,
                    versions.c.status == "running",
                )
                .values(
                    status="ready" if file_key else "failed",
                    file_key=file_key,
                    model_used=model,
                    error=error,
                    lease_until=None,
                    updated_at=now_utc(),
                )
            )

    async def recover_queue(self, limit=24):
        now = now_utc()
        async with self.engine.begin() as conn:
            await conn.execute(
                update(versions)
                .where(
                    versions.c.status == "running",
                    versions.c.lease_until < now,
                )
                .values(
                    status="failed",
                    lease_until=None,
                    updated_at=now,
                    error="任务执行超时或被中断，计费结果未知；请核对后手动重做",
                )
            )
            return (
                (
                    await conn.execute(
                        select(versions.c.id)
                        .where(versions.c.status == "queued")
                        .order_by(
                            versions.c.created_at,
                            versions.c.id,
                        )
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )

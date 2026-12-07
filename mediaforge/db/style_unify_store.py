from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from mediaforge.db.tables import GalleryFolderTable, StyleUnifyJobTable, now_utc

jobs = StyleUnifyJobTable.__table__
folders = GalleryFolderTable.__table__
FolderFilter = Literal["all", "unfiled"] | UUID
LEASE = timedelta(minutes=15)
LEASE_EXPIRED = "任务执行超时或被中断，计费结果未知；请核对后手动重试"
ACTIVE = {"queued", "running"}
LEGACY_RETRYABLE = {"failed", "review_required"}
REVIEWABLE = {"ready", "review_required"}
TERMINAL = REVIEWABLE | {"failed"}


class StyleUnifyError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(value)


def _expired(item: dict, now: datetime) -> bool:
    lease_until = item.get("lease_until")
    return not lease_until or datetime.fromisoformat(lease_until) <= now


def _lost_attempt(item: dict) -> dict:
    outcome = {**item, "status": "failed", "error": LEASE_EXPIRED}
    outcome.pop("lease_until", None)
    return outcome


def _check_attempt(item: dict, attempt: int | None) -> None:
    if attempt is not None and attempt != item["attempt"]:
        raise StyleUnifyError(409, "图片版本已更新，请刷新后重试")


def trial_is_approved(state: dict, trial: dict) -> bool:
    if not state["trial_approved"] or not trial.get("result_key"):
        return False
    review = state.get("trial_review")
    if review is None:
        return trial["status"] == "ready"
    return trial["status"] in REVIEWABLE and review["attempt"] == trial["attempt"]


class StyleUnifyStore:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def submission(
        self, tenant_id: UUID | str, key: UUID | str, digest: str
    ) -> RowMapping | None:
        async with self.engine.connect() as conn:
            row = (
                await conn.execute(
                    select(jobs).where(
                        jobs.c.tenant_id == _uuid(tenant_id), jobs.c.idempotency_key == str(key)
                    )
                )
            ).mappings().one_or_none()
        if row is not None and row["request_digest"] != digest:
            raise StyleUnifyError(409, "此幂等键已用于不同请求")
        return row

    async def create(
        self,
        tenant_id: UUID | str,
        user_id: UUID | str,
        key: UUID | str,
        digest: str,
        snapshot: dict,
        *,
        folder_id: UUID | None = None,
    ) -> RowMapping:
        tenant_id = _uuid(tenant_id)
        items = {
            item["asset_id"]: {"status": "waiting", "attempt": 0} for item in snapshot["items"]
        }
        items[snapshot["trial_asset_id"]] = {"status": "queued", "attempt": 1}
        now = now_utc()
        try:
            async with self._write() as conn:
                if folder_id is not None:
                    await self._lock_folder(conn, tenant_id, folder_id)
                result = await conn.execute(
                    insert(jobs)
                    .values(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        created_by=_uuid(user_id),
                        idempotency_key=str(key),
                        request_digest=digest,
                        snapshot=snapshot,
                        state={"trial_approved": False, "items": items},
                        active=True,
                        gallery_folder_id=folder_id,
                        created_at=now,
                        updated_at=now,
                    )
                    .returning(jobs)
                )
                return result.mappings().one()
        except (IntegrityError, StyleUnifyError):
            existing = await self.submission(tenant_id, key, digest)
            if existing is None:
                raise
            return existing

    async def list_jobs(
        self, tenant_id: UUID | str, offset: int, limit: int, *, folder: FolderFilter = "all",
    ) -> list[RowMapping]:
        query = select(jobs).where(jobs.c.tenant_id == _uuid(tenant_id))
        if folder == "unfiled":
            query = query.where(jobs.c.gallery_folder_id.is_(None))
        elif isinstance(folder, UUID):
            query = query.where(jobs.c.gallery_folder_id == folder)
        async with self.engine.connect() as conn:
            result = await conn.execute(
                query.order_by(jobs.c.created_at.desc(), jobs.c.id.desc())
                .offset(offset)
                .limit(limit)
            )
            return list(result.mappings())

    async def move_jobs(
        self, tenant_id: UUID, folder_id: UUID | None, job_ids: list[UUID],
    ) -> int:
        unique_ids = set(job_ids)
        async with self._write() as conn:
            if folder_id is not None:
                await self._lock_folder(conn, tenant_id, folder_id)
            if not unique_ids:
                return 0
            owned = (jobs.c.tenant_id == tenant_id, jobs.c.id.in_(unique_ids))
            locked = await conn.scalars(
                select(jobs.c.id).where(*owned).order_by(jobs.c.id).with_for_update()
            )
            if len(locked.all()) != len(unique_ids):
                raise StyleUnifyError(404, "找不到当前工作区的风格统一任务")
            moved = await conn.scalars(
                update(jobs)
                .where(*owned, jobs.c.gallery_folder_id.is_distinct_from(folder_id))
                .values(gallery_folder_id=folder_id)
                .returning(jobs.c.id)
            )
            return len(moved.all())

    async def get(self, tenant_id: UUID | str, job_id: UUID | str) -> RowMapping:
        async with self.engine.connect() as conn:
            return await self._owned(conn, tenant_id, job_id)

    async def approve_trial(
        self,
        tenant_id: UUID | str,
        job_id: UUID | str,
        *,
        attempt: int | None = None,
        note: str = "",
        reviewer_id: UUID | str | None = None,
    ) -> RowMapping:
        async with self._write() as conn:
            row = await self._owned(conn, tenant_id, job_id, lock=True)
            state = row["state"]
            trial = state["items"][row["snapshot"]["trial_asset_id"]]
            _check_attempt(trial, attempt)
            allowed = {"ready"} if attempt is None else REVIEWABLE
            if trial["status"] not in allowed or not trial.get("result_key"):
                raise StyleUnifyError(409, "仅可确认已有结果且已完成质检或待核查的试修图")
            note = note.strip()
            if trial["status"] == "review_required" and not note:
                raise StyleUnifyError(422, "确认待核查的试修图时必须填写备注")
            if trial_is_approved(state, trial) and state.get("trial_review"):
                return row
            now = now_utc()
            state["trial_approved"] = True
            state["trial_review"] = {
                "attempt": trial["attempt"],
                "note": note,
                "reviewed_at": now.isoformat(),
                "reviewer_id": str(reviewer_id) if reviewer_id is not None else None,
            }
            return await self._save(conn, row, now=now)

    async def run_remaining(self, tenant_id: UUID | str, job_id: UUID | str) -> RowMapping:
        async with self._write() as conn:
            row = await self._owned(conn, tenant_id, job_id, lock=True)
            state = row["state"]
            trial = state["items"][row["snapshot"]["trial_asset_id"]]
            if not trial_is_approved(state, trial):
                raise StyleUnifyError(409, "须先确认当前版本的试修图")
            waiting = [item for item in state["items"].values() if item["status"] == "waiting"]
            if not waiting:
                raise StyleUnifyError(409, "没有等待执行的图片")
            for item in waiting:
                item.update(status="queued", attempt=item["attempt"] + 1)
            return await self._save(conn, row)

    async def retry(
        self,
        tenant_id: UUID | str,
        job_id: UUID | str,
        asset_id: UUID | str,
        *,
        attempt: int | None = None,
        instruction: str = "",
    ) -> RowMapping:
        async with self._write() as conn:
            row = await self._owned(conn, tenant_id, job_id, lock=True)
            state = row["state"]
            items = state["items"]
            asset_id = str(asset_id)
            item = items.get(asset_id)
            if item is None:
                raise StyleUnifyError(404, "找不到本任务的图片")
            _check_attempt(item, attempt)
            if attempt is None:
                can_retry = item["status"] in LEGACY_RETRYABLE
            else:
                can_retry = item["status"] == "failed" or (
                    item["status"] in REVIEWABLE and bool(item.get("result_key"))
                )
            if not can_retry:
                raise StyleUnifyError(409, "当前状态没有可重试的结果")

            previous = {key: value for key, value in item.items() if key != "history"}
            if asset_id == row["snapshot"]["trial_asset_id"]:
                state["trial_approved"] = False
                if review := state.pop("trial_review", None):
                    previous["trial_review"] = review
            queued = {
                "status": "queued",
                "attempt": item["attempt"] + 1,
                "history": [*item.get("history", []), previous],
            }
            if instruction := instruction.strip():
                queued["instruction"] = instruction
            items[asset_id] = queued
            return await self._save(conn, row)

    async def recover_queue(self) -> list[tuple[UUID, str, int]]:
        async with self.engine.connect() as conn:
            result = await conn.scalars(
                select(jobs.c.id).where(jobs.c.active).order_by(jobs.c.created_at, jobs.c.id)
            )
            active_ids = result.all()

        queue = []
        for job_id in active_ids:
            async with self._write() as conn:
                row = await self._locked(conn, job_id)
                if row is None or not row["active"]:
                    continue
                now = now_utc()
                items = row["state"]["items"]
                expired = False
                for asset_id, item in items.items():
                    if item["status"] == "queued":
                        queue.append((job_id, asset_id, item["attempt"]))
                    elif item["status"] == "running" and _expired(item, now):
                        items[asset_id] = _lost_attempt(item)
                        expired = True
                if expired:
                    await self._save(conn, row, now=now)
        return queue

    async def claim(self, job_id: UUID | str, asset_id: UUID | str, attempt: int) -> dict | None:
        """Claim an attempt and return its snapshot, source item and retry context."""
        async with self._write() as conn:
            row = await self._locked(conn, job_id)
            asset_id = str(asset_id)
            if row is None or not row["active"]:
                return None
            item = row["state"]["items"].get(asset_id)
            if item is None or item["status"] != "queued" or item["attempt"] != attempt:
                return None
            now = now_utc()
            item.update(status="running", lease_until=(now + LEASE).isoformat())
            await self._save(conn, row, now=now)
            snapshot = row["snapshot"]
            return {
                "job_id": row["id"],
                "tenant_id": row["tenant_id"],
                "created_by": row["created_by"],
                "asset_id": asset_id,
                "attempt": attempt,
                "instruction": item.get("instruction"),
                "edit_base_key": next(
                    (
                        entry["result_key"]
                        for entry in reversed(item.get("history", []))
                        if entry.get("result_key")
                    ),
                    None,
                ),
                "snapshot": snapshot,
                "item": next(item for item in snapshot["items"] if item["asset_id"] == asset_id),
            }

    async def finish(
        self,
        job_id: UUID | str,
        asset_id: UUID | str,
        attempt: int,
        *,
        status: str,
        result_key: str | None = None,
        checks: dict | None = None,
        error: str | None = None,
    ) -> bool:
        if status not in TERMINAL:
            raise ValueError(f"Invalid terminal status: {status!r}")
        async with self._write() as conn:
            row = await self._locked(conn, job_id)
            asset_id = str(asset_id)
            if row is None or not row["active"]:
                return False
            items = row["state"]["items"]
            item = items.get(asset_id)
            if item is None or item["status"] != "running" or item["attempt"] != attempt:
                return False
            now = now_utc()
            if _expired(item, now):
                items[asset_id] = _lost_attempt(item)
                await self._save(conn, row, now=now)
                return False

            outcome = {**item, "status": status}
            outcome.pop("lease_until", None)
            for name, value in (("result_key", result_key), ("checks", checks), ("error", error)):
                if value is not None:
                    outcome[name] = value
            items[asset_id] = outcome
            await self._save(conn, row, now=now)
            return True

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.begin() as conn:
            if conn.dialect.name == "sqlite":
                await conn.exec_driver_sql("BEGIN IMMEDIATE")
            yield conn

    async def _lock_folder(self, conn: AsyncConnection, tenant_id: UUID, folder_id: UUID) -> None:
        query = (
            select(folders.c.id)
            .where(folders.c.tenant_id == tenant_id, folders.c.id == folder_id)
            .with_for_update()
        )
        if await conn.scalar(query) is None:
            raise StyleUnifyError(404, "文件夹不存在或不可访问")

    async def _owned(
        self,
        conn: AsyncConnection,
        tenant_id: UUID | str,
        job_id: UUID | str,
        *,
        lock: bool = False,
    ) -> RowMapping:
        query = select(jobs).where(jobs.c.id == _uuid(job_id), jobs.c.tenant_id == _uuid(tenant_id))
        if lock:
            query = query.with_for_update()
        row = (await conn.execute(query)).mappings().one_or_none()
        if row is None:
            raise StyleUnifyError(404, "找不到当前工作区的风格统一任务")
        return row

    async def _locked(self, conn: AsyncConnection, job_id: UUID | str) -> RowMapping | None:
        query = select(jobs).where(jobs.c.id == _uuid(job_id)).with_for_update()
        return (await conn.execute(query)).mappings().one_or_none()

    async def _save(
        self, conn: AsyncConnection, row: RowMapping, *, now: datetime | None = None
    ) -> RowMapping:
        state = row["state"]
        active = any(item["status"] in ACTIVE for item in state["items"].values())
        result = await conn.execute(
            update(jobs)
            .where(jobs.c.id == row["id"])
            .values(state=state, active=active, updated_at=now or now_utc())
            .returning(jobs)
        )
        return result.mappings().one()

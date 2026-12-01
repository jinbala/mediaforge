"""保存监控目标，并协调定时 worker 对同一采集时段的写入。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select

from mediaforge.db.engine import get_session
from mediaforge.db.tables import AmazonMonitorSampleTable as Sample
from mediaforge.db.tables import AmazonMonitorTable as Target
from mediaforge.db.tables import UserTable
from mediaforge.models.amazon_monitor import (
    MonitorAlert,
    MonitorHistory,
    MonitorObservation,
    MonitorSample,
    MonitorTarget,
    MonitorThresholds,
)
from mediaforge.rag.amazon_research import normalize_source

MAX_TARGETS = 20
HISTORY_SIZE = 90
INTERVAL = timedelta(days=1)
LEASE = timedelta(minutes=3)


class MonitorLimit(ValueError):
    pass


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _view(row: Target) -> MonitorTarget:
    return MonitorTarget(
        id=row.id,
        asin=row.asin,
        keyword=row.keyword,
        source_url=normalize_source("product", row.asin),
        enabled=row.enabled,
        next_at=_utc(row.next_at),
        thresholds=MonitorThresholds.model_validate(row.thresholds or {}),
    )


def _owned(owner: tuple[UUID, UUID]):
    return select(Target).where(Target.tenant_id == owner[0], Target.user_id == owner[1])


async def create_target(owner: tuple[UUID, UUID], asin: str, keyword: str) -> MonitorTarget:
    async with get_session() as session:
        # 锁定账号，让并发创建也遵守去重与每账号数量限制。
        account = await session.scalar(
            select(UserTable.user_id)
            .where(
                UserTable.user_id == owner[1],
                UserTable.tenant_id == owner[0],
                UserTable.status == "active",
            )
            .with_for_update()
        )
        if account is None:
            raise LookupError
        key = keyword.casefold()
        existing = await session.scalar(
            _owned(owner).where(
                Target.asin == asin,
                Target.keyword_key == key,
            )
        )
        if existing:
            return _view(existing)
        count = await session.scalar(select(func.count()).select_from(_owned(owner).subquery()))
        if count >= MAX_TARGETS:
            raise MonitorLimit(f"每个账号最多保存 {MAX_TARGETS} 个监控目标。")
        row = Target(
            tenant_id=owner[0],
            user_id=owner[1],
            asin=asin,
            keyword=keyword,
            keyword_key=key,
            enabled=True,
            next_at=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()
        return _view(row)


async def list_targets(owner: tuple[UUID, UUID]) -> list[MonitorTarget]:
    async with get_session() as session:
        rows = await session.scalars(_owned(owner).order_by(Target.asin, Target.keyword, Target.id))
        return [_view(row) for row in rows]


async def get_history(owner: tuple[UUID, UUID], monitor_id: UUID) -> MonitorHistory | None:
    async with get_session() as session:
        row = await session.scalar(_owned(owner).where(Target.id == monitor_id))
        if row is None:
            return None
        history = await session.scalars(
            select(Sample)
            .where(
                Sample.monitor_id == monitor_id,
            )
            .order_by(Sample.scheduled_at.desc())
            .limit(HISTORY_SIZE)
        )
        samples = [
            MonitorSample(scheduled_at=_utc(item.scheduled_at), **item.observation)
            for item in history
        ]
        target = _view(row)
        last_valid = next((
            _utc(sample.observed_at) for sample in samples
            if sample.status != "failed"
            and (sample.search_rank is not None if target.keyword else sample.price is not None or bool(sample.bsr))
        ), None)
        return MonitorHistory(target=target, samples=samples, last_observed_at=last_valid,
                              stale=bool(target.enabled and last_valid
                                         and datetime.now(UTC) - last_valid > timedelta(hours=target.thresholds.stale_hours)))


async def set_thresholds(
    owner: tuple[UUID, UUID], monitor_id: UUID, thresholds: MonitorThresholds,
) -> MonitorTarget | None:
    async with get_session() as session:
        row = await session.scalar(_owned(owner).where(Target.id == monitor_id).with_for_update())
        if row is None:
            return None
        row.thresholds = thresholds.model_dump()
        return _view(row)


def observation_alerts(
    current: MonitorObservation, recent: list[MonitorObservation], thresholds: MonitorThresholds,
) -> list[MonitorAlert]:
    if current.status == "failed":
        return []
    older = [sample for sample in recent if sample.status != "failed"]
    alerts: list[MonitorAlert] = []
    if current.price is not None and current.currency and thresholds.price_percent:
        baseline = next((sample for sample in older if sample.currency == current.currency and sample.price), None)
        if baseline and baseline.price:
            change = (current.price - baseline.price) * 100 / baseline.price
            if abs(change) >= thresholds.price_percent:
                alerts.append(MonitorAlert(metric="price", label=current.currency, previous=baseline.price,
                                           current=current.price, change=round(change, 2),
                                           threshold=thresholds.price_percent, baseline_at=baseline.observed_at))
    if thresholds.bsr_positions:
        for rank in {rank.category_key: rank for rank in current.bsr}.values():
            baseline = next((
                (sample, entry.rank) for sample in older for entry in sample.bsr
                if entry.category_key == rank.category_key
            ), None)
            if baseline:
                sample, previous_rank = baseline
                change = rank.rank - previous_rank
                if abs(change) >= thresholds.bsr_positions:
                    alerts.append(MonitorAlert(metric="bsr", label=rank.category, previous=previous_rank,
                                               current=rank.rank, change=change, threshold=thresholds.bsr_positions,
                                               baseline_at=sample.observed_at))
    if current.search_rank is not None and current.sponsored is not None and thresholds.search_positions:
        baseline = next((sample for sample in older
                         if sample.search_rank is not None and sample.sponsored == current.sponsored), None)
        if baseline and baseline.search_rank is not None:
            change = current.search_rank - baseline.search_rank
            if abs(change) >= thresholds.search_positions:
                alerts.append(MonitorAlert(metric="search", label="关键词排名", previous=baseline.search_rank,
                                           current=current.search_rank, change=change, threshold=thresholds.search_positions,
                                           baseline_at=baseline.observed_at))
    return alerts


async def set_enabled(
    owner: tuple[UUID, UUID],
    monitor_id: UUID,
    enabled: bool,
) -> MonitorTarget | None:
    async with get_session() as session:
        row = await session.scalar(_owned(owner).where(Target.id == monitor_id).with_for_update())
        if row is None:
            return None
        row.enabled = enabled
        return _view(row)


async def delete_target(owner: tuple[UUID, UUID], monitor_id: UUID) -> bool:
    async with get_session() as session:
        row = await session.scalar(_owned(owner).where(Target.id == monitor_id).with_for_update())
        if row is None:
            return False
        await session.execute(delete(Sample).where(Sample.monitor_id == monitor_id))
        await session.delete(row)
        return True


async def claim_due(now: datetime) -> tuple[MonitorTarget, UUID] | None:
    async with get_session() as session:
        row = await session.scalar(
            select(Target)
            .join(
                UserTable,
                (Target.user_id == UserTable.user_id) & (Target.tenant_id == UserTable.tenant_id),
            )
            .where(
                UserTable.status == "active",
                Target.enabled.is_(True),
                Target.next_at <= now,
                or_(Target.lease_until.is_(None), Target.lease_until <= now),
            )
            .order_by(Target.next_at, Target.id)
            .limit(1)
            .with_for_update(of=Target, skip_locked=True)
        )
        if row is None:
            return None
        row.lease_token = uuid4()
        row.lease_until = now + LEASE
        return _view(row), row.lease_token


async def save_observation(
    target: MonitorTarget,
    token: UUID,
    observation: MonitorObservation,
) -> bool:
    now = datetime.now(UTC)
    async with get_session() as session:
        row = await session.scalar(select(Target).where(Target.id == target.id).with_for_update())
        # 租约过期并被其他 worker 重新领取后，过时结果不能覆盖新采样。
        if row is None or row.lease_token != token or _utc(row.next_at) != target.next_at:
            return False
        thresholds = _view(row).thresholds
        recent = await session.scalars(select(Sample.observation).where(
            Sample.monitor_id == row.id,
        ).order_by(Sample.scheduled_at.desc()).limit(HISTORY_SIZE))
        alerts = observation_alerts(observation, [MonitorObservation.model_validate(item) for item in recent], thresholds)
        session.add(
            Sample(
                monitor_id=row.id,
                scheduled_at=row.next_at,
                observation=MonitorSample(scheduled_at=target.next_at, alerts=alerts,
                                          **observation.model_dump()).model_dump(mode="json", exclude={"scheduled_at"}),
            )
        )
        # 服务停机错过的时段只补采一次，避免恢复时向 Amazon 补发积压请求。
        row.next_at = max(now, target.next_at) + INTERVAL
        row.lease_token = None
        row.lease_until = None
        await session.flush()
        last_kept = await session.scalar(
            select(Sample.scheduled_at)
            .where(
                Sample.monitor_id == row.id,
            )
            .order_by(Sample.scheduled_at.desc())
            .offset(HISTORY_SIZE - 1)
            .limit(1)
        )
        if last_kept is not None:
            await session.execute(
                delete(Sample).where(
                    Sample.monitor_id == row.id,
                    Sample.scheduled_at < last_kept,
                )
            )
        return True

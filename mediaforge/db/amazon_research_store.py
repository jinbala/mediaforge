import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from mediaforge.db.engine import get_session
from mediaforge.db.tables import AmazonResearchRunTable as Run
from mediaforge.models.amazon_product import (
    ProductCosts,
    ProductFinanceRevision,
    ProductMediaReview,
    ProductMediaReviewInput,
)
from mediaforge.models.amazon_research import AmazonResearchReport
from mediaforge.models.amazon_research_run import (
    TRANSLATION_KEYS,
    AmazonResearchRun,
    AmazonResearchRunRequest,
    AmazonResearchRunSummary,
    AmazonResearchSnapshot,
    RetryTarget,
)
from mediaforge.rag.amazon_store_analysis import archive, summarize_archive
from mediaforge.rag.amazon_store_collection import page_id
from mediaforge.workers.amazon_product_analysis import analyze_product, analyze_product_media

LEASE = timedelta(seconds=120)
QUEUE_WAIT = timedelta(minutes=5)
ACTIVE = ("queued", "running")
TERMINAL = ("done", "partial_fail", "failed", "queue_failed")


class ResearchRunConflict(ValueError):
    pass


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def source_key(mode: str, url: str) -> str:
    return f"amazon:US:store:{page_id(url)}" if mode == "store" else f"amazon:US:{mode}:{url}"


def _fingerprint(inputs: AmazonResearchRunRequest) -> str:
    payload = inputs.model_dump(mode="json", exclude={"source", "submission_id", "site"})
    if inputs.context is None:
        payload.pop("context", None)
    if not inputs.supplemental_notes:
        payload.pop("supplemental_notes", None)
    if not inputs.authorized_reviews:
        payload.pop("authorized_reviews", None)
    else:
        # 新增可选字段不能改变已提交过的授权评论请求指纹。
        for review in payload["authorized_reviews"]:
            if review["helpful"] is None:
                review.pop("helpful")
    # 旧店铺活跃任务的指纹不包含后来新增的类目参数。
    if inputs.mode == "store":
        payload.pop("category", None)
    # 不改变已在队列中的旧店铺和类目任务指纹。
    if inputs.mode != "product":
        payload.pop("product_costs", None)
    payload["source"] = source_key(inputs.mode, inputs.source)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _owner(owner: tuple[UUID, UUID]):
    return and_(Run.tenant_id == owner[0], Run.user_id == owner[1])


def _summary(row: Run) -> AmazonResearchRunSummary:
    status = row.status
    if status in ACTIVE and _utc(row.lease_until) <= datetime.now(UTC):
        status = "interrupted"
    return AmazonResearchRunSummary(
        id=row.id,
        source=row.source,
        mode=row.mode,
        status=status,
        stage=row.stage,
        title=row.title,
        canonical_source=row.canonical_source,
        attempt=row.attempt,
        created_at=_utc(row.created_at),
        updated_at=_utc(row.updated_at),
    )


def _view(row: Run) -> AmazonResearchRun:
    data = _summary(row)
    snapshot = AmazonResearchSnapshot.model_validate(row.snapshot)
    if data.mode == "store" and snapshot.product_archive is None and snapshot.evidence:
        # 兼容早期已保存的栏目，以当时的原始样本补算，采集时间保持原值。
        snapshot.product_archive = summarize_archive(archive(snapshot))
    return AmazonResearchRun(
        **data.model_dump(),
        inputs=AmazonResearchRunRequest.model_validate(row.inputs),
        error="队列或工作进程停止更新，可从已保存进度恢复。"
        if data.status == "interrupted"
        else row.error,
        report=AmazonResearchReport.model_validate(row.report) if row.report else None,
        snapshot=snapshot,
    )


async def submit_run(
    owner: tuple[UUID, UUID], inputs: AmazonResearchRunRequest
) -> tuple[AmazonResearchRun, bool]:
    active_key = _fingerprint(inputs)
    now = datetime.now(UTC)
    async with get_session() as session:
        candidate = Run(
            tenant_id=owner[0],
            user_id=owner[1],
            mode=inputs.mode,
            source=inputs.source,
            canonical_source=source_key(inputs.mode, inputs.source),
            active_key=active_key,
            submission_id=inputs.submission_id,
            status="queued",
            stage="queue",
            lease_until=now + QUEUE_WAIT,
            inputs=inputs.model_dump(mode="json"),
            snapshot=AmazonResearchSnapshot().model_dump(mode="json"),
        )
        if inputs.submission_id:
            previous = await session.scalar(
                select(Run).where(_owner(owner), Run.submission_id == inputs.submission_id)
            )
            if previous:
                if (
                    _fingerprint(AmazonResearchRunRequest.model_validate(previous.inputs))
                    != active_key
                ):
                    raise ResearchRunConflict("提交标识已用于其他调研参数。")
                return _view(previous), False
        # 唯一索引负责跨 Gateway 进程并发去重，完成后释放 active_key，后续可另建历史快照。
        try:
            async with session.begin_nested():
                session.add(candidate)
                await session.flush()
            return _view(candidate), True
        except IntegrityError:
            criteria = Run.active_key == active_key
            if inputs.submission_id:
                criteria = or_(criteria, Run.submission_id == inputs.submission_id)
            previous = await session.scalar(
                select(Run).where(_owner(owner), criteria).order_by(Run.created_at.desc()).limit(1)
            )
            if previous is None:
                raise
            if _fingerprint(AmazonResearchRunRequest.model_validate(previous.inputs)) != active_key:
                raise ResearchRunConflict("提交标识已用于其他调研参数。") from None
            return _view(previous), False


async def list_runs(
    owner: tuple[UUID, UUID], before: datetime | None = None, before_id: UUID | None = None
) -> list[AmazonResearchRunSummary]:
    query = select(Run).where(_owner(owner))
    if before and before_id:
        query = query.where(
            or_(Run.created_at < before, and_(Run.created_at == before, Run.id > before_id))
        )
    elif before:
        # 兼容旧时间游标；新游标同时携带 ID，避免同一时间戳的记录被跳过。
        query = query.where(Run.created_at < before)
    async with get_session() as session:
        rows = await session.scalars(query.order_by(Run.created_at.desc(), Run.id).limit(30))
        return [_summary(row) for row in rows]


async def get_run(owner: tuple[UUID, UUID], run_id: UUID) -> AmazonResearchRun | None:
    async with get_session() as session:
        row = await session.scalar(select(Run).where(_owner(owner), Run.id == run_id))
        return _view(row) if row else None


async def previous_run(
    owner: tuple[UUID, UUID], current: AmazonResearchRun,
) -> AmazonResearchRun | None:
    async with get_session() as session:
        row = await session.scalar(
            select(Run).where(
                _owner(owner), Run.mode == current.mode,
                Run.canonical_source == current.canonical_source,
                Run.created_at < current.created_at, Run.report.is_not(None),
                Run.status.in_(("done", "partial_fail")),
            ).order_by(Run.created_at.desc(), Run.id.desc()).limit(1)
        )
        return _view(row) if row else None


async def save_media_review(
    owner: tuple[UUID, UUID], run_id: UUID, review: ProductMediaReviewInput,
) -> AmazonResearchRun | None:
    async with get_session() as session:
        row = await session.scalar(
            select(Run).where(_owner(owner), Run.id == run_id).with_for_update()
        )
        if row is None:
            return None
        run = _view(row)
        depth = run.snapshot.product_depth
        page = depth.overview if depth else None
        if run.status not in TERMINAL or page is None:
            raise ResearchRunConflict("请等待单品采集结束并取得商品页媒体。")
        rows = page.images if review.kind == "image" else page.videos
        if (
            review.collected_at != page.collected_at
            or review.position > len(rows)
            or rows[review.position - 1].url != review.media_url
        ):
            raise ResearchRunConflict("媒体快照已变更，请重新打开任务后审阅。")
        # 绑定到本次采集的实际图位。锁住任务行，防止重试与审阅互相覆盖。
        existing = next((
            item for item in depth.media_reviews
            if (item.kind, item.position) == (review.kind, review.position)
        ), None)
        if existing and existing.model_dump(exclude={"asin", "reviewed_at"}) == review.model_dump():
            return run
        now = datetime.now(UTC)
        depth.media_reviews = [item for item in depth.media_reviews if item is not existing]
        depth.media_reviews.append(
            ProductMediaReview(**review.model_dump(), asin=page.product.asin, reviewed_at=now)
        )
        if depth.analysis:
            media = analyze_product_media(depth, depth.analysis.image_plan)
            depth.analysis.sections = [
                media if item.req == media.req else item for item in depth.analysis.sections
            ]
        row.snapshot = run.snapshot.model_dump(mode="json")
        row.updated_at = now
        await session.flush()
        return _view(row)


async def save_product_costs(
    owner: tuple[UUID, UUID], run_id: UUID, costs: ProductCosts,
) -> AmazonResearchRun | None:
    async with get_session() as session:
        row = await session.scalar(
            select(Run).where(_owner(owner), Run.id == run_id).with_for_update()
        )
        if row is None:
            return None
        run = _view(row)
        depth = run.snapshot.product_depth
        if (
            run.mode != "product"
            or run.status not in TERMINAL
            or depth is None
            or depth.overview is None
        ):
            raise ResearchRunConflict("请等待采集结束并取得单品商品页后再复算。")
        if depth.finance_costs == costs and depth.analysis is not None:
            return run
        # 从同一份证据重算财务专题和决策，保留人工媒体审阅与原始采集时间。
        previous_costs = depth.finance_costs if depth.finance_costs is not None else run.inputs.product_costs
        previous_finance = depth.analysis.finance if depth.analysis is not None else None
        now = datetime.now(UTC)
        depth.finance_costs = costs
        depth.analysis = analyze_product(depth, run.inputs.product_costs)
        depth.finance_history = [*depth.finance_history[-19:], ProductFinanceRevision(
            saved_at=now, attempt=run.attempt, previous_costs=previous_costs, costs=costs,
            previous_finance=previous_finance, finance=depth.analysis.finance,
        )]
        row.snapshot = run.snapshot.model_dump(mode="json")
        row.updated_at = now
        await session.flush()
        return _view(row)


async def retry_run(
    owner: tuple[UUID, UUID],
    run_id: UUID,
    target: RetryTarget,
    item_key: str | None = None,
) -> tuple[AmazonResearchRun | None, bool]:
    now = datetime.now(UTC)
    try:
        async with get_session() as session:
            row = await session.scalar(
                select(Run).where(_owner(owner), Run.id == run_id).with_for_update()
            )
            if row is None:
                return None, False
            run = _view(row)
            if run.status in ACTIVE:
                return run, False
            if run.attempt >= 6:
                raise ResearchRunConflict("此任务已达到重试上限，可以从表单创建新的调研。")
            retryable = [
                item
                for item in run.snapshot.evidence
                if item.status in {"pending", "failed", "incomplete"}
                and item.code not in {"sample_limit", "duplicate", "store_mismatch",
                                      "board_mismatch", "no_product_inputs"}
                and (item_key is None or item.key == item_key)
            ]
            if target == "resume" and run.status not in {"queue_failed", "interrupted"}:
                raise ResearchRunConflict("当前任务没有中断或派发失败。")
            if target == "translation":
                if (item_key is not None or not run.report
                        or run.status not in {"done", "partial_fail"}):
                    raise ResearchRunConflict("当前任务没有可补译的已保存报告。")
                if run.snapshot.translation_status == "success":
                    raise ResearchRunConflict("当前报告没有待补译字段。")
                key = TRANSLATION_KEYS[run.mode]
                step = next((item for item in run.snapshot.evidence if item.key == key), None)
                if step:
                    step.status = "pending"
                run.snapshot.translation_status = "pending"
            if target == "failed":
                if not retryable:
                    raise ResearchRunConflict("当前没有可重试的采集或分析项。")
                for item in retryable:
                    item.status = "pending"
            inputs = run.inputs
            # 重试沿用原调研 ID 及成功样本，增加尝试版本，延迟抵达的旧消息不能覆盖新状态。
            row.active_key = _fingerprint(inputs)
            row.attempt += 1
            row.status, row.stage = "queued", f"retry-{target}"
            row.error, row.lease_token = None, None
            row.lease_until, row.updated_at = now + QUEUE_WAIT, now
            row.snapshot = run.snapshot.model_dump(mode="json")
            await session.flush()
            return _view(row), True
    except IntegrityError as exc:
        raise ResearchRunConflict("同参数调研正在运行，请从历史记录查看。") from exc


async def record_queue_failure(run_id: UUID, attempt: int) -> None:
    async with get_session() as session:
        await session.execute(
            update(Run)
            .where(Run.id == run_id, Run.attempt == attempt, Run.status == "queued")
            .values(
                status="queue_failed",
                active_key=None,
                updated_at=datetime.now(UTC),
                error="调研任务未能进入队列，可恢复本任务。",
            )
        )


async def claim_run(
    run_id: UUID, attempt: int
) -> tuple[AmazonResearchRun | None, UUID | None, bool]:
    now, token = datetime.now(UTC), uuid4()
    async with get_session() as session:
        # 有效租约内只有一个 worker 可以更新。崩溃后的重投等到租约到期再继续。
        row = (
            await session.execute(
                update(Run)
                .where(
                    Run.id == run_id,
                    Run.attempt == attempt,
                    or_(
                        Run.status == "queued",
                        and_(Run.status == "running", Run.lease_until <= now),
                    ),
                )
                .values(
                    status="running", lease_token=token, lease_until=now + LEASE, updated_at=now
                )
                .returning(Run)
            )
        ).scalar_one_or_none()
        if row:
            return _view(row), token, False
        running = await session.scalar(
            select(Run.id).where(
                Run.id == run_id,
                Run.attempt == attempt,
                Run.status == "running",
            )
        )
        return None, None, running is not None


async def checkpoint(
    run: AmazonResearchRun,
    token: UUID,
    stage: str,
    *,
    status: str = "running",
    error: str | None = None,
) -> None:
    now = datetime.now(UTC)
    data = dict(
        stage=stage,
        status=status,
        updated_at=now,
        lease_until=now + LEASE,
        error=error,
        snapshot=run.snapshot.model_dump(mode="json"),
        canonical_source=source_key(run.mode, run.snapshot.store_root or run.source),
    )
    if run.report:
        data["report"] = run.report.model_dump(mode="json")
        data["title"] = run.report.title_zh or run.report.title
    if status in TERMINAL:
        data.update(active_key=None, lease_token=None, completed_at=now)
    async with get_session() as session:
        result = await session.execute(
            update(Run)
            .where(
                Run.id == run.id,
                Run.attempt == run.attempt,
                Run.lease_token == token,
                Run.status == "running",
            )
            .values(**data)
        )
        if not result.rowcount:
            raise ResearchRunConflict("任务已由其他工作进程接管。")


async def prior_store_snapshots(
    run: AmazonResearchRun,
) -> list[tuple[UUID, AmazonResearchSnapshot]]:
    # 店铺新品比较只读取同一账号、同一规范店铺的近期已完成快照。
    canonical = source_key(run.mode, run.snapshot.store_root or run.source)
    async with get_session() as session:
        owner = (
            await session.execute(select(Run.tenant_id, Run.user_id).where(Run.id == run.id))
        ).one()
        rows = (
            await session.execute(
                select(Run.id, Run.snapshot)
                .where(
                    _owner(owner),
                    Run.canonical_source == canonical,
                    Run.id != run.id,
                    Run.created_at < run.created_at,
                    Run.status.in_(("done", "partial_fail")),
                    Run.stage == "report",
                )
                .order_by(Run.created_at.desc(), Run.id)
                .limit(3)
            )
        ).all()
    return [(run_id, AmazonResearchSnapshot.model_validate(snapshot)) for run_id, snapshot in rows]

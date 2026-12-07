from datetime import datetime
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from kombu.exceptions import OperationalError
from loguru import logger
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from mediaforge.db import amazon_monitor_store as monitors
from mediaforge.db import amazon_research_store as store
from mediaforge.db import research_image_brief_store as briefs
from mediaforge.db import research_workspace_store as workspace
from mediaforge.gateway.dependencies import get_current_principal, get_tenant_only
from mediaforge.gateway.middleware.rate_limit import limiter
from mediaforge.models.amazon_category import CategoryInputs
from mediaforge.models.amazon_monitor import (
    MonitorHistory,
    MonitorRequest,
    MonitorStateUpdate,
    MonitorTarget,
    MonitorThresholds,
)
from mediaforge.models.amazon_product import ProductCosts, ProductMediaReviewInput
from mediaforge.models.amazon_research import AmazonResearchReport, AmazonResearchRequest
from mediaforge.models.amazon_research_comparison import ResearchRunComparison
from mediaforge.models.amazon_research_export import ResearchEvidenceBundle, ResearchReportIndex
from mediaforge.models.amazon_research_run import (
    AmazonResearchRun,
    AmazonResearchRunRequest,
    AmazonResearchRunSummary,
    RetryTarget,
)
from mediaforge.models.amazon_script_tools import (
    FbaInput,
    HsInput,
    KeywordInput,
    LandedInput,
    ListingInput,
    PpcInput,
    ScriptInput,
    ScriptOutput,
)
from mediaforge.models.amazon_skills import SkillDefinition, SkillId, SkillReport, SkillRequest
from mediaforge.models.tenant import Tenant
from mediaforge.models.research_image_brief import ResearchImageBrief, ResearchImageBriefInput
from mediaforge.models.research_workspace import CandidateDecision, CandidateSource, ResearchCandidate, SavedToolResult, ToolDownload
from mediaforge.models.user import User
from mediaforge.orchestrator.tasks import process_amazon_research
from mediaforge.rag.amazon_category_collection import board_identity, normalize_board
from mediaforge.rag.amazon_research import (
    AmazonFetchError,
    AmazonSourceError,
    amazon_public_client,
    normalize_source,
    run_amazon_research,
    search_url,
)
from mediaforge.rag.amazon_script_samples import lookup_hs, sample_keywords, sample_products
from mediaforge.rag.amazon_store_collection import collect_market_listing
from mediaforge.workers.amazon_fba_fees import calculate_fba
from mediaforge.workers.amazon_landed_cost import calculate_landed
from mediaforge.workers.amazon_research_comparison import compare_research_runs
from mediaforge.workers.amazon_research_export import (
    build_evidence_bundle,
    build_report_index,
    build_report_markdown,
)
from mediaforge.workers.amazon_skill_definitions import SKILLS
from mediaforge.workers.amazon_skills import generate_skill_report

router = APIRouter(prefix="/api/v1/research", tags=["research"])


@router.post("/amazon", response_model=AmazonResearchReport)
@limiter.limit("8/minute")
async def research_amazon(
    request: Request,
    body: AmazonResearchRequest,
    _tenant: Tenant = Depends(get_tenant_only),
) -> AmazonResearchReport:
    # 原有单次查询入口保留，深调研与跨设备快照走新任务资源。
    try:
        return await run_amazon_research(body)
    except AmazonSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AmazonFetchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/amazon/tools", response_model=ScriptOutput)
@limiter.limit("8/minute")
async def research_amazon_tool(
    request: Request,
    body: ScriptInput,
    _tenant: Tenant = Depends(get_tenant_only),
) -> ScriptOutput:
    start = monotonic()
    try:
        if isinstance(body, KeywordInput):
            result = await sample_keywords(body)
        elif isinstance(body, (ListingInput, PpcInput)):
            result = await sample_products(body)
        elif isinstance(body, FbaInput):
            result = calculate_fba(body)
        elif isinstance(body, LandedInput):
            result = calculate_landed(body)
        elif isinstance(body, HsInput):
            result = await lookup_hs(body)
    except AmazonSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AmazonFetchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    # 脚本报告只使用本次入参和公开来源，不记录商品词、报关资料和响应正文。
    logger.info("Amazon tool report={} tool={} status={} duration_ms={}",
                result.report_id, result.tool, result.status, round((monotonic() - start) * 1000))
    return result


@router.get("/amazon/skills", response_model=list[SkillDefinition])
async def list_amazon_skills(_tenant: Tenant = Depends(get_tenant_only)) -> list[SkillDefinition]:
    return list(SKILLS.values())


@router.post("/amazon/skills/{req}", response_model=SkillReport)
@limiter.limit("12/minute")
async def generate_amazon_skill(
    request: Request, req: SkillId, body: SkillRequest,
    _tenant: Tenant = Depends(get_tenant_only),
) -> SkillReport:
    try:
        return await generate_skill_report(req, body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AmazonFetchError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _owner(principal: tuple[User, Tenant]) -> tuple[UUID, UUID]:
    user, tenant = principal
    # 没有创建账号的旧式 API Key 沿用原查询权限，归属到个人历史需要真实账号。
    if user.user_id.int == 0:
        raise HTTPException(status_code=403, detail="调研历史需通过账号或账号创建的 API Key 访问。")
    return tenant.tenant_id, user.user_id


@router.post("/amazon/runs/{run_id}/image-briefs", response_model=ResearchImageBrief, status_code=201)
async def create_image_brief(
    run_id: UUID, body: ResearchImageBriefInput,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> ResearchImageBrief:
    brief = await briefs.create_brief(_owner(principal), run_id, body)
    if brief is None:
        raise HTTPException(404, "调研记录不存在或无法访问")
    return brief


@router.get("/amazon/image-briefs", response_model=list[ResearchImageBrief])
async def list_image_briefs(
    run_id: UUID | None = None,
    offset: int = Query(0, ge=0, le=10000),
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> list[ResearchImageBrief]:
    return await briefs.list_briefs(_owner(principal), run_id=run_id, offset=offset)


@router.get("/amazon/image-briefs/{brief_id}", response_model=ResearchImageBrief)
async def get_image_brief(
    brief_id: UUID, principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> ResearchImageBrief:
    result = await briefs.list_briefs(_owner(principal), brief_id=brief_id, limit=1)
    if not result:
        raise HTTPException(404, "图片需求不存在或无法访问")
    return result[0]


@router.get("/amazon/monitors", response_model=list[MonitorTarget])
async def list_amazon_monitors(
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> list[MonitorTarget]:
    return await monitors.list_targets(_owner(principal))


@router.post("/amazon/monitors", response_model=MonitorTarget)
@limiter.limit("8/minute")
async def add_amazon_monitor(
    request: Request,
    body: MonitorRequest,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> MonitorTarget:
    owner = _owner(principal)
    try:
        asin = normalize_source("product", body.source).rsplit("/", 1)[-1]
        keyword = " ".join(body.keyword.split())
        if keyword:
            search_url(keyword)
        return await monitors.create_target(owner, asin, keyword)
    except AmazonSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except monitors.MonitorLimit as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=403, detail="监控功能需要有效的账号。") from exc


@router.get("/amazon/monitors/{monitor_id}", response_model=MonitorHistory)
async def get_amazon_monitor(
    monitor_id: UUID,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> MonitorHistory:
    history = await monitors.get_history(_owner(principal), monitor_id)
    if history is None:
        raise HTTPException(status_code=404, detail="未找到监控目标。")
    return history


@router.put("/amazon/monitors/{monitor_id}", response_model=MonitorTarget)
async def update_amazon_monitor(
    monitor_id: UUID,
    body: MonitorStateUpdate,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> MonitorTarget:
    target = await monitors.set_enabled(_owner(principal), monitor_id, body.enabled)
    if target is None:
        raise HTTPException(status_code=404, detail="未找到监控目标。")
    return target


@router.put("/amazon/monitors/{monitor_id}/thresholds", response_model=MonitorTarget)
async def update_amazon_monitor_thresholds(
    monitor_id: UUID, body: MonitorThresholds,
    principal=Depends(get_current_principal),
):
    target = await monitors.set_thresholds(_owner(principal), monitor_id, body)
    if target is None:
        raise HTTPException(status_code=404, detail="监控目标不存在")
    return target


@router.delete("/amazon/monitors/{monitor_id}", status_code=204)
async def remove_amazon_monitor(
    monitor_id: UUID,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> None:
    if not await monitors.delete_target(_owner(principal), monitor_id):
        raise HTTPException(status_code=404, detail="未找到监控目标。")


async def _owned_run(owner: tuple[UUID, UUID], run_id: UUID) -> AmazonResearchRun:
    run = await store.get_run(owner, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="未找到调研任务。")
    return run


def _has_sample(run: AmazonResearchRun, asin: str | None) -> bool:
    return bool(asin and (
        asin in run.snapshot.asin_sources
        or (run.report and (
            (run.report.product and run.report.product.asin == asin)
            or any(item.asin == asin for item in run.report.listings)
        ))
    ))


@router.get("/amazon/candidates", response_model=list[ResearchCandidate])
async def list_candidates(offset: int = Query(0, ge=0), principal=Depends(get_current_principal)):
    return await workspace.list_entries(_owner(principal), "candidate", offset)


@router.post("/amazon/runs/{run_id}/candidates/{asin}", response_model=ResearchCandidate)
async def add_candidate(run_id: UUID, asin: str = Path(pattern=r"^[A-Z0-9]{10}$"), principal=Depends(get_current_principal)):
    owner = _owner(principal)
    run = await _owned_run(owner, run_id)
    if not _has_sample(run, asin):
        raise HTTPException(422, "该 ASIN 不在这次调研的样本中")
    report = run.report
    listing = report.product if report and report.product and report.product.asin == asin else next(
        (item for item in report.listings if item.asin == asin), None,
    ) if report else None
    depth = run.snapshot.product_depth
    finance = depth.analysis.finance if depth and depth.analysis else None
    collection = build_evidence_bundle(run).collection_range
    source = CandidateSource(
        run_id=run.id, attempt=run.attempt, mode=run.mode, site=run.snapshot.site,
        url=run.canonical_source, collected_at=report.collected_at if report else collection.collected_to,
        sources_observed=collection.observed_source_count, sample_count=collection.unique_asin_count,
        facts=listing.model_dump(mode="json", include={"asin", "title", "price", "rating", "rating_count"}) if listing else {},
        assumptions={"costs": (depth.finance_costs or run.inputs.product_costs).model_dump(mode="json")
                     if depth and (depth.finance_costs or run.inputs.product_costs) else None,
                     "currency": run.snapshot.currency, "finance": finance.assumptions if finance else []},
        missing=[*(report.warnings if report else []), *(finance.missing if finance else ["缺少单品成本情景"])],
    ).model_dump(mode="json")

    def add_source(data: dict) -> dict:
        candidate = data or ResearchCandidate(asin=asin, sources=[]).model_dump(mode="json")
        if source not in candidate["sources"]:
            if len(candidate["sources"]) >= 100:
                raise HTTPException(409, "该候选已保存 100 份证据，请先导出留档")
            candidate["sources"] = [*candidate["sources"], source]
        return candidate

    return await workspace.update_entry(owner, "candidate", asin, add_source, create=True)


@router.put("/amazon/candidates/{asin}", response_model=ResearchCandidate)
async def decide_candidate(body: CandidateDecision, asin: str = Path(pattern=r"^[A-Z0-9]{10}$"), principal=Depends(get_current_principal)):
    updated = await workspace.update_entry(_owner(principal), "candidate", asin, lambda data: {**data, **body.model_dump()})
    if updated is None:
        raise HTTPException(404, "找不到该候选商品")
    return updated


@router.get("/amazon/tool-projects")
async def list_tool_projects(offset: int = Query(0, ge=0), principal=Depends(get_current_principal)):
    return await workspace.list_entries(_owner(principal), "tool", offset)


@router.put("/amazon/tool-projects")
async def save_tool_project(body: SavedToolResult, principal=Depends(get_current_principal)):
    project = body.project.strip()
    if not project or body.inputs.tool != body.report.tool or len(body.model_dump_json()) > 512_000:
        raise HTTPException(422, "请填写项目名，并使用同一个工具的输入及报告")
    payload = body.model_dump(mode="json")
    payload["project"] = project
    return await workspace.update_entry(
        _owner(principal), "tool", f"{project}:{body.report.report_id}",
        lambda data: {**payload, "downloads": data.get("downloads", [])}, create=True,
    )


@router.post("/amazon/tool-projects/download")
async def record_tool_download(body: ToolDownload, principal=Depends(get_current_principal)):
    from mediaforge.db.tables import now_utc

    def record(data: dict) -> dict:
        return {**data, "downloads": [*data.get("downloads", [])[-99:], now_utc().isoformat()]}

    updated = await workspace.update_entry(_owner(principal), "tool", f"{body.project}:{body.report_id}", record)
    if updated is None:
        raise HTTPException(404, "找不到该项目报告")
    return updated


async def _enqueue(run: AmazonResearchRun, owner: tuple[UUID, UUID]) -> AmazonResearchRun:
    # 先提交数据库，再通知 worker，派发失败也保留可恢复的任务标识。
    try:
        await run_in_threadpool(
            process_amazon_research.apply_async,
            args=(str(run.id), run.attempt),
            task_id=f"amazon-research-{run.id}-{run.attempt}",
            queue="low",
            retry=False,
            ignore_result=True,
        )
    except (OperationalError, RedisError, OSError) as exc:
        logger.warning("Amazon research run={} phase=queue error={}", run.id, type(exc).__name__)
        await store.record_queue_failure(run.id, run.attempt)
    return await _owned_run(owner, run.id)


@router.post("/amazon/runs", status_code=202, response_model=AmazonResearchRun)
@limiter.limit("8/minute")
async def submit_amazon_run(
    request: Request,
    body: AmazonResearchRunRequest,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> AmazonResearchRun:
    owner = _owner(principal)
    try:
        if body.mode != "product" and body.authorized_reviews:
            raise AmazonSourceError("授权评论仅用于单品调研任务。")
        if body.mode != "product" and body.product_costs is not None:
            raise AmazonSourceError("单品成本仅用于单品调研任务。")
        if body.mode == "bestsellers":
            body.source = normalize_board(body.source)
            body.category = body.category or CategoryInputs()
            children = {}
            for source in body.category.subcategories:
                url = normalize_board(source)
                identity = board_identity(url)
                if identity != board_identity(body.source):
                    children.setdefault(identity, url)
            body.category.subcategories = list(children.values())
        else:
            body.source = normalize_source(body.mode, body.source)
            if body.category is not None:
                raise AmazonSourceError("子类目和成本假设仅用于类目榜单任务。")
        body.keyword = body.keyword.strip()
        body.review_samples = body.review_samples.strip() if body.mode == "product" else ""
        body.supplemental_notes = body.supplemental_notes.strip()
    except AmazonSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.context is not None:
        parent = await _owned_run(owner, body.context.run_id)
        if parent.mode == body.mode or (body.mode == "product" and (
            body.context.asin != body.source.rsplit("/", 1)[-1]
            or not _has_sample(parent, body.context.asin)
        )) or (parent.mode == "bestsellers" and not _has_sample(parent, body.context.asin)):
            raise HTTPException(status_code=422, detail="来源任务未包含该调研方向的商品样本。")
    try:
        run, created = await store.submit_run(owner, body)
    except store.ResearchRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _enqueue(run, owner) if created else run


@router.get("/amazon/runs", response_model=list[AmazonResearchRunSummary])
async def history_amazon_runs(
    before: datetime | None = None,
    before_id: UUID | None = None,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> list[AmazonResearchRunSummary]:
    return await store.list_runs(_owner(principal), before, before_id)


@router.get("/amazon/runs/{run_id}", response_model=AmazonResearchRun)
async def get_amazon_run(
    run_id: UUID,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> AmazonResearchRun:
    return await _owned_run(_owner(principal), run_id)


@router.put("/amazon/runs/{run_id}/media-review", response_model=AmazonResearchRun)
async def review_amazon_media(
    run_id: UUID,
    body: ProductMediaReviewInput,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> AmazonResearchRun:
    try:
        run = await store.save_media_review(_owner(principal), run_id, body)
    except store.ResearchRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if run is None:
        raise HTTPException(status_code=404, detail="未找到调研任务。")
    return run


@router.put("/amazon/runs/{run_id}/product-costs", response_model=AmazonResearchRun)
async def recalculate_amazon_product(
    run_id: UUID,
    body: ProductCosts,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> AmazonResearchRun:
    try:
        run = await store.save_product_costs(_owner(principal), run_id, body)
    except store.ResearchRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if run is None:
        raise HTTPException(status_code=404, detail="未找到调研任务。")
    return run


@router.get("/amazon/runs/{run_id}/reports", response_model=ResearchReportIndex)
async def index_amazon_reports(
    run_id: UUID, principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> ResearchReportIndex:
    return build_report_index(await _owned_run(_owner(principal), run_id))


@router.get("/amazon/runs/{run_id}/reports/{section}")
async def read_amazon_report(
    run_id: UUID, section: str,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> dict[str, str]:
    run = await _owned_run(_owner(principal), run_id)
    try:
        markdown = await run_in_threadpool(
            build_report_markdown, run, None if section == "full" else section,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="未找到该专题。") from exc
    return {"markdown": markdown}


@router.get("/amazon/runs/{run_id}/evidence", response_model=ResearchEvidenceBundle)
async def read_amazon_evidence(
    run_id: UUID, principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> ResearchEvidenceBundle:
    run = await _owned_run(_owner(principal), run_id)
    return await run_in_threadpool(build_evidence_bundle, run)


@router.get("/amazon/runs/{run_id}/comparison", response_model=ResearchRunComparison)
async def compare_amazon_history(
    run_id: UUID, principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> ResearchRunComparison:
    owner = _owner(principal)
    run = await _owned_run(owner, run_id)
    return compare_research_runs(run, await store.previous_run(owner, run))


@router.get("/amazon/runs/{run_id}/samples/{asin}/store")
@limiter.limit("8/minute")
async def resolve_amazon_sample_store(
    request: Request, run_id: UUID, asin: str = Path(pattern=r"^[A-Z0-9]{10}$"),
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> dict[str, str]:
    run = await _owned_run(_owner(principal), run_id)
    if run.mode != "bestsellers" or not _has_sample(run, asin):
        raise HTTPException(status_code=404, detail="未找到该榜单商品样本。")
    # 榜单卡片通常不含店铺地址；只在用户点击时读取本站商品详情核对跳转来源。
    async with amazon_public_client() as client:
        listing = await collect_market_listing(client, asin)
    if listing.problem:
        raise HTTPException(status_code=502, detail=listing.problem)
    if not listing.store_url:
        raise HTTPException(status_code=404, detail="商品页未公开可用的品牌店铺链接。")
    return {"url": listing.store_url}


@router.post("/amazon/runs/{run_id}/retry", status_code=202, response_model=AmazonResearchRun)
@limiter.limit("8/minute")
async def retry_amazon_run(
    request: Request,
    run_id: UUID,
    target: RetryTarget,
    item_key: str | None = None,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
) -> AmazonResearchRun:
    owner = _owner(principal)
    try:
        run, queued = await store.retry_run(owner, run_id, target, item_key)
    except store.ResearchRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if run is None:
        raise HTTPException(status_code=404, detail="未找到调研任务。")
    return await _enqueue(run, owner) if queued else run

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from mediaforge.db.job_store import IdempotencyConflict, JobStore
from mediaforge.db.research_image_brief_store import list_briefs
from mediaforge.gateway.dependencies import check_role, get_current_principal, get_job_store
from mediaforge.gateway.middleware.rate_limit import limiter
from mediaforge.models.job import BatchSubmitPayload
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.orchestrator.dispatcher import dispatch_generation_job, quote_generation

router = APIRouter(prefix="/api/v1/batch")


def _submission_key(user: User, key: UUID) -> str:
    return f"batch:{user.user_id}:{key}"


@router.post("/quote")
async def get_generation_quote(
    payload: BatchSubmitPayload,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    return await quote_generation(store, tenant, payload)


@router.post("/quotes")
async def get_draft_quotes(
    payloads: Annotated[list[BatchSubmitPayload], Body(min_length=1, max_length=100)],
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    if any(payload.total_skus != 1 for payload in payloads):
        raise HTTPException(status_code=422, detail="每条草稿须包含一款商品")
    return [await quote_generation(store, tenant, payload) for payload in payloads]


@router.post("/submit")
@limiter.limit("10/minute")
async def submit_batch(
    request: Request,
    payload: BatchSubmitPayload,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
    idempotency_key: Annotated[UUID | None, Header()] = None,
    x_submission_user: Annotated[UUID | None, Header()] = None,
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    if x_submission_user is not None and x_submission_user != user.user_id:
        raise HTTPException(status_code=409, detail="登录账号已切换，请重新登录后核对回执")
    for brief_id in {sku.research_brief_id for sku in payload.skus if sku.research_brief_id}:
        if not await list_briefs((tenant.tenant_id, user.user_id), brief_id=brief_id, limit=1):
            raise HTTPException(status_code=422, detail="图片需求不存在或无法访问，请重新选择")
    try:
        job_id = await dispatch_generation_job(
            tenant, payload, store,
            idempotency_key=_submission_key(user, idempotency_key) if idempotency_key else None,
            created_by=str(user.user_id) if idempotency_key else None,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(status_code=202, content={"job_id": job_id, "status": "running"})


@router.get("/submissions/{key}")
async def get_submission(
    key: UUID,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    job = await store.get_job_by_idempotency(str(tenant.tenant_id), _submission_key(user, key))
    if job is None:
        raise HTTPException(status_code=404, detail="暂未查到提交回执")
    return {"job_id": str(job["job_id"]), "status": job["status"]}

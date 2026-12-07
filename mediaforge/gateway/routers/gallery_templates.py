from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

from mediaforge.db.gallery_template_store import GalleryTemplateStore, TemplateProductError
from mediaforge.db.job_store import IdempotencyConflict, JobStore
from mediaforge.gateway.dependencies import check_role, get_current_principal, get_job_store
from mediaforge.models.gallery_template import TemplateBatchProduct
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.observability.cost_tracker import CostTracker
from mediaforge.orchestrator.dispatcher import dispatch_job_items
from mediaforge.workers.openrouter_client import get_image_models

router = APIRouter(prefix="/api/v1/gallery", tags=["gallery"])
DISPATCH_WARNING = "任务已创建，队列回执待核实，系统将自动重试投递。请勿重复提交。"


class TemplateBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_ids: list[UUID] = Field(min_length=1, max_length=12)
    direction: str = Field(strict=True, max_length=500)
    product: TemplateBatchProduct

    @field_validator("asset_ids")
    @classmethod
    def distinct_assets(cls, asset_ids: list[UUID]) -> list[UUID]:
        if len(set(asset_ids)) != len(asset_ids):
            raise ValueError("模板素材不能重复")
        return asset_ids

    @field_validator("direction")
    @classmethod
    def valid_direction(cls, direction: str) -> str:
        if "\x00" in direction:
            raise ValueError("调整要求不能含有空字符")
        return direction


class TemplateBatchItem(BaseModel):
    asset_id: UUID
    job_id: UUID | None
    error: str | None


class TemplateBatchResponse(BaseModel):
    items: list[TemplateBatchItem]


@router.get("/template-batches/{idempotency_key}/receipt", response_model=TemplateBatchResponse)
async def get_template_batch_receipt(
    idempotency_key: UUID,
    response: Response,
    principal: Annotated[tuple[User, Tenant], Depends(get_current_principal)],
    store: Annotated[JobStore, Depends(get_job_store)],
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    receipt = await GalleryTemplateStore(store.engine).get_receipt(
        tenant.tenant_id, user.user_id, idempotency_key,
    )
    cache_control = "private, no-store"
    if receipt is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "template_batch_receipt_not_found", "msg": "暂未找到该批次的提交回执"},
            headers={"Cache-Control": cache_control},
        )
    response.headers["Cache-Control"] = cache_control
    return receipt


@router.post("/template-batches", status_code=202, response_model=TemplateBatchResponse)
async def submit_template_batch(
    payload: TemplateBatchRequest,
    idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")],
    principal: Annotated[tuple[User, Tenant], Depends(get_current_principal)],
    store: Annotated[JobStore, Depends(get_job_store)],
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    templates = GalleryTemplateStore(store.engine)
    try:
        result, pending = await templates.create_batch(
            tenant, user.user_id, idempotency_key, payload.asset_ids, payload.direction,
            payload.product,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TemplateProductError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not pending:
        return result

    dispatch_warning = False
    tenant_id = str(tenant.tenant_id)
    for item in result["items"]:
        job_id = item["job_id"]
        if job_id is None or job_id not in pending:
            continue
        job_payload = pending[job_id]
        try:
            await dispatch_job_items(store, job_id, tenant_id, job_payload)
            job_items = await store.get_job_items(job_id)
            uncertain = any(job_item["status"] == "dispatch_unknown" for job_item in job_items)
        except Exception:
            logger.exception("Unable to confirm dispatch for gallery template job {}", job_id)
            uncertain = True
        if uncertain:
            item["error"] = DISPATCH_WARNING
            dispatch_warning = True

    if dispatch_warning:
        try:
            await templates.save_dispatch_receipt(
                tenant.tenant_id, user.user_id, idempotency_key, result,
            )
        except SQLAlchemyError:
            logger.exception(
                "Unable to save dispatch warning for gallery batch {}", idempotency_key,
            )

    for job_id, job_payload in pending.items():
        try:
            alias = job_payload.image_model.value
            model = get_image_models().get(alias, alias)
            await CostTracker().record(tenant_id, job_id, [{"model": model, "count": 1}])
        except Exception:
            logger.exception("Unable to record cost estimate for gallery template job {}", job_id)
    return result

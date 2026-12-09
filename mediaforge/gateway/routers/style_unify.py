from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from mediaforge.db.engine import get_engine
from mediaforge.db.gallery_trash import is_trashed
from mediaforge.db.recolor_store import RecolorError, RecolorStore, request_hash
from mediaforge.db.tables import GalleryUploadTable
from mediaforge.db.style_unify_store import (
    FolderFilter,
    StyleUnifyError,
    StyleUnifyStore,
    trial_is_approved,
)
from mediaforge.gateway.dependencies import check_role, get_current_principal
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.orchestrator.recolor import asset_object_key, input_object_key, workspace_file_url
from mediaforge.storage import get_storage

router = APIRouter(prefix="/api/v1/style-unify/jobs", tags=["style-unify"])
Principal = Annotated[tuple[User, Tenant], Depends(get_current_principal)]


def get_style_store() -> StyleUnifyStore:
    return StyleUnifyStore(get_engine())


Store = Annotated[StyleUnifyStore, Depends(get_style_store)]


class StyleCreate(BaseModel):
    sku_id: str = Field(min_length=1, max_length=128)
    reference_asset_id: UUID | None = None
    reference_upload_url: str | None = Field(default=None, min_length=1, max_length=2048)
    target_asset_ids: list[UUID] = Field(min_length=1, max_length=12)
    trial_asset_id: UUID
    requirements: str = Field(default="", max_length=1000)
    confirm_same_product: bool = False
    folder_id: UUID | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if bool(self.reference_asset_id) == bool(self.reference_upload_url):
            raise ValueError("请选择一张图库标准图或上传一张标准图")
        targets = set(self.target_asset_ids)
        if len(targets) != len(self.target_asset_ids) or self.reference_asset_id in targets:
            raise ValueError("目标图不得重复，标准图不能作为目标图")
        if self.trial_asset_id not in targets:
            raise ValueError("试修图必须是已选目标图")
        return self


class TrialApproval(BaseModel):
    attempt: int = Field(strict=True, ge=1)
    note: str = Field(default="", max_length=1000)


class ItemRetry(BaseModel):
    attempt: int = Field(strict=True, ge=1)
    instruction: str = Field(default="", max_length=1000)


class MoveStyleJobs(BaseModel):
    folder_id: UUID | None
    job_ids: list[UUID] = Field(max_length=100)


async def _snapshot(store: StyleUnifyStore, tenant_id: UUID, payload: StyleCreate) -> dict:
    asset_ids = list(payload.target_asset_ids)
    if payload.reference_asset_id:
        asset_ids.append(payload.reference_asset_id)
    assets = await RecolorStore(store.engine).source_assets(tenant_id, asset_ids, allow_manual_approved=True)
    if any(row["sku_id"] != payload.sku_id for row in assets.values()):
        raise StyleUnifyError(422, "标准图和目标图必须属于所选 SKU")
    if len({row["job_id"] for row in assets.values()}) > 1 and not payload.confirm_same_product:
        raise StyleUnifyError(422, "跨任务时请确认这些图片是同一实际商品")
    storage = get_storage()

    def source_key(asset_id: UUID) -> str:
        row = assets[asset_id]
        key = asset_object_key(storage, row["file_path"])
        if not key.startswith(f"assets/{tenant_id}/{row['job_id']}/"):
            raise StyleUnifyError(422, "生成图存储路径与来源任务不匹配")
        return key

    if payload.reference_asset_id:
        reference = source_key(payload.reference_asset_id)
    else:
        reference_url = payload.reference_upload_url or ""
        bases = ["/api/v1/files"]
        if storage.public_base_url:
            bases.append(storage.public_base_url.rstrip("/"))
        gallery_key = next((
            reference_url.removeprefix(f"{base}/")
            for base in bases if reference_url.startswith(f"{base}/")
            and reference_url.removeprefix(f"{base}/").startswith(f"gallery/uploads/{tenant_id}/")
        ), None)
        if gallery_key is not None:
            table = GalleryUploadTable.__table__
            async with store.engine.connect() as connection:
                uploaded_id = await connection.scalar(select(table.c.id).where(
                    table.c.tenant_id == tenant_id,
                    table.c.object_key == gallery_key,
                    ~is_trashed(tenant_id, "uploaded", table.c.id),
                ))
            if uploaded_id is None:
                raise StyleUnifyError(422, "所选导入图片已移除或不可访问")
            reference = gallery_key
        else:
            reference = input_object_key(storage, reference_url, tenant_id, ())
            if not reference.startswith(f"uploads/{tenant_id}/"):
                raise StyleUnifyError(422, "请上传标准图或使用图库图片标识")
    items = []
    for asset_id in payload.target_asset_ids:
        key = source_key(asset_id)
        if key == reference or any(item["source_key"] == key for item in items):
            raise StyleUnifyError(422, "标准图和目标图必须是不同文件，目标图不得重复")
        items.append({"asset_id": str(asset_id), "source_key": key,
                      "source_url": workspace_file_url(key)})
    return {
        "sku_id": payload.sku_id,
        "reference_key": reference,
        "reference_url": workspace_file_url(reference),
        "requirements": payload.requirements.strip(),
        "trial_asset_id": str(payload.trial_asset_id),
        "items": items,
    }


def _result_url(item: dict) -> str | None:
    key = item.get("result_key")
    return workspace_file_url(key) if key else None


def _view(row) -> dict:
    snapshot, state = row["snapshot"], row["state"]
    items = []
    for item in snapshot["items"]:
        result = state["items"][item["asset_id"]]
        public_item = {
            "asset_id": item["asset_id"], "source_url": item["source_url"],
            "status": result["status"], "attempt": result["attempt"], "error": result.get("error"),
            "checks": result.get("checks"), "result_url": _result_url(result),
        }
        if "instruction" in result:
            public_item["instruction"] = result["instruction"]
        if history := result.get("history"):
            public_item["history"] = [
                {
                    "attempt": entry["attempt"],
                    "instruction": entry.get("instruction", ""),
                    "result_url": _result_url(entry),
                    "status": entry["status"],
                }
                for entry in history
            ]
        items.append(public_item)
    trial_approved = trial_is_approved(state, state["items"][snapshot["trial_asset_id"]])
    public_job = {
        "id": row["id"], "created_at": row["created_at"], "items": items,
        "folder_id": row["gallery_folder_id"],
        "trial_approved": trial_approved,
        "sku_id": snapshot["sku_id"], "reference_url": snapshot["reference_url"],
        "requirements": snapshot["requirements"], "trial_asset_id": snapshot["trial_asset_id"],
    }
    review = state.get("trial_review")
    if trial_approved and review and review["reviewer_id"] is not None:
        public_job["trial_review"] = review
    return public_job


async def _view_action(action):
    try:
        return _view(await action)
    except StyleUnifyError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.post("", status_code=201)
async def create(
    payload: StyleCreate, principal: Principal, store: Store,
    key: Annotated[UUID, Header(alias="Idempotency-Key")],
):
    user, tenant = principal
    check_role(user, "admin", "operator")
    data = payload.model_dump(mode="json")
    if payload.folder_id is None:
        del data["folder_id"]
    digest = request_hash(data)
    try:
        if prior := await store.submission(tenant.tenant_id, key, digest):
            return _view(prior)
        snapshot = await _snapshot(store, tenant.tenant_id, payload)
        return _view(await store.create(
            tenant.tenant_id, user.user_id, key, digest, snapshot, folder_id=payload.folder_id,
        ))
    except (StyleUnifyError, RecolorError) as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.get("")
async def list_jobs(
    principal: Principal, store: Store, offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=50), folder: FolderFilter = "all",
):
    rows = await store.list_jobs(principal[1].tenant_id, offset, limit + 1, folder=folder)
    return {"items": [_view(row) for row in rows[:limit]], "has_more": len(rows) > limit}


@router.put("/folders")
async def move_jobs(payload: MoveStyleJobs, principal: Principal, store: Store):
    user, tenant = principal
    check_role(user, "admin", "operator")
    try:
        moved = await store.move_jobs(tenant.tenant_id, payload.folder_id, payload.job_ids)
    except StyleUnifyError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    return {"moved": moved}


@router.get("/{job_id}")
async def get_job(job_id: UUID, principal: Principal, store: Store):
    return await _view_action(store.get(principal[1].tenant_id, job_id))


@router.post("/{job_id}/approve-trial")
async def approve_trial(
    job_id: UUID, principal: Principal, store: Store, payload: TrialApproval | None = None,
):
    user, tenant = principal
    check_role(user, "admin", "operator", "reviewer")
    return await _view_action(store.approve_trial(
        tenant.tenant_id, job_id, reviewer_id=user.user_id,
        attempt=payload.attempt if payload else None, note=payload.note if payload else "",
    ))


@router.post("/{job_id}/run")
async def run(job_id: UUID, principal: Principal, store: Store):
    check_role(principal[0], "admin", "operator")
    return await _view_action(store.run_remaining(principal[1].tenant_id, job_id))


@router.post("/{job_id}/items/{asset_id}/retry")
async def retry(
    job_id: UUID, asset_id: UUID, principal: Principal, store: Store,
    payload: ItemRetry | None = None,
):
    check_role(principal[0], "admin", "operator")
    return await _view_action(store.retry(
        principal[1].tenant_id, job_id, asset_id,
        attempt=payload.attempt if payload else None,
        instruction=payload.instruction if payload else "",
    ))

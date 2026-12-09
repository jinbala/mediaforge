from datetime import datetime, timezone
import json
from pathlib import PurePosixPath
import re
from tempfile import SpooledTemporaryFile
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from starlette.background import BackgroundTask

from mediaforge.db.job_store import JobStore
from mediaforge.db.tables import AssetReviewTable, AssetTable, AuditLogTable, JobTable
from mediaforge.gateway.dependencies import check_role, get_current_principal, get_job_store
from mediaforge.models.job import generation_slots
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.storage import ObjectTooLargeError, get_storage

router = APIRouter(prefix="/api/v1/tasks")
jobs = JobTable.__table__
assets = AssetTable.__table__
reviews = AssetReviewTable.__table__
audit = AuditLogTable.__table__
MAX_EXPORT_BYTES = 256 * 1024 * 1024
MAX_EXPORT_SLOTS = 300
QC_FAILURE_MARKER = "生成图质量检查未通过:"


class AssetReview(BaseModel):
    decision: Literal["approved", "revise", "discard"]
    reasons: list[Literal["design", "color", "text", "pattern", "texture", "details", "platform", "other"]] = Field(default_factory=list, max_length=8)
    note: str = Field("", max_length=1000)
    final: bool = False

    @model_validator(mode="after")
    def check_decision(self):
        if self.decision == "approved" and self.reasons:
            raise ValueError("存在缺陷的图片不能标为可上架")
        if self.final and self.decision != "approved":
            raise ValueError("请选择可上架版本作为定稿")
        if self.decision != "approved" and not (self.reasons or self.note.strip()):
            raise ValueError("请填写退回原因")
        return self


class ExportRequest(BaseModel):
    sku_ids: list[str] = Field(default_factory=list, max_length=MAX_EXPORT_SLOTS)
    platforms: list[str] = Field(default_factory=list, max_length=16)
    allow_partial: bool = False


async def _job(connection, tenant_id: UUID, job_id: UUID, *, lock: bool = False):
    query = select(jobs).where(jobs.c.job_id == job_id, jobs.c.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update()
    row = (await connection.execute(query)).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="任务不存在或当前企业无权访问")
    return row


@router.get("/{job_id}/reviews")
async def list_reviews(
    job_id: UUID, principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    _, tenant = principal
    async with store.engine.connect() as connection:
        await _job(connection, tenant.tenant_id, job_id)
        rows = (await connection.execute(select(reviews).select_from(
            reviews.join(assets, assets.c.asset_id == reviews.c.asset_id)
        ).where(assets.c.job_id == job_id))).mappings().all()
        exports = (await connection.execute(select(
            audit.c.user_id, audit.c.created_at, audit.c.metadata
        ).where(
            audit.c.tenant_id == tenant.tenant_id,
            audit.c.action == "task_export",
            audit.c.metadata["job_id"].as_string() == str(job_id),
        ).order_by(audit.c.created_at.desc()).limit(20))).mappings().all()
    return {"reviews": [dict(row) for row in rows], "exports": [dict(row) for row in exports]}


@router.put("/{job_id}/reviews/{asset_id}")
async def review_asset(
    job_id: UUID, asset_id: UUID, payload: AssetReview,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    check_role(user, "admin", "reviewer")
    async with store.engine.begin() as connection:
        await _job(connection, tenant.tenant_id, job_id, lock=True)
        asset = (await connection.execute(select(assets).where(
            assets.c.job_id == job_id, assets.c.asset_id == asset_id,
        ))).mappings().first()
        if not asset or not asset["file_path"]:
            raise HTTPException(status_code=404, detail="找不到该版本的图片文件")
        if payload.decision == "approved" and asset["status"] != "success":
            raise HTTPException(status_code=409, detail="此版本没有通过生成检查，不能设为可上架")
        if payload.final:
            slot = select(assets.c.asset_id).where(
                assets.c.job_id == job_id, assets.c.sku_id == asset["sku_id"],
                assets.c.output_type == asset["output_type"], assets.c.platform == asset["platform"],
            )
            await connection.execute(update(reviews).where(reviews.c.asset_id.in_(slot)).values(final=False))
        values = {**payload.model_dump(), "reviewer_id": user.user_id, "updated_at": datetime.now(timezone.utc)}
        await connection.execute(insert(reviews).values(asset_id=asset_id, **values).on_conflict_do_update(
            index_elements=[reviews.c.asset_id], set_=values,
        ))
        await connection.execute(audit.insert().values(
            user_id=user.user_id, tenant_id=tenant.tenant_id, action="asset_review",
            metadata={"job_id": str(job_id), "asset_id": str(asset_id), **payload.model_dump()},
        ))
    return {"asset_id": asset_id, **values}


@router.post("/{job_id}/reviews/{asset_id}/manual-approve")
async def manually_approve_failed_asset(
    job_id: UUID, asset_id: UUID,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    check_role(user, "admin", "reviewer")
    async with store.engine.begin() as connection:
        await _job(connection, tenant.tenant_id, job_id, lock=True)
        asset = (await connection.execute(select(assets).where(
            assets.c.job_id == job_id, assets.c.asset_id == asset_id,
        ))).mappings().first()
        if not asset or not asset["file_path"]:
            raise HTTPException(status_code=404, detail="找不到该版本的图片文件")
        if asset["status"] != "failed" or QC_FAILURE_MARKER not in (asset["error_msg"] or ""):
            raise HTTPException(status_code=409, detail="仅可人工通过有文件的质检失败素材")

        slot = select(assets.c.asset_id).where(
            assets.c.job_id == job_id, assets.c.sku_id == asset["sku_id"],
            assets.c.output_type == asset["output_type"], assets.c.platform == asset["platform"],
        )
        await connection.execute(update(reviews).where(reviews.c.asset_id.in_(slot)).values(final=False))
        values = {
            "decision": "approved", "reasons": [],
            "note": "人工通过机器质检失败素材", "final": True,
            "reviewer_id": user.user_id, "updated_at": datetime.now(timezone.utc),
        }
        await connection.execute(insert(reviews).values(asset_id=asset_id, **values).on_conflict_do_update(
            index_elements=[reviews.c.asset_id], set_=values,
        ))
        await connection.execute(audit.insert().values(
            user_id=user.user_id, tenant_id=tenant.tenant_id, action="asset_manual_approval",
            metadata={"job_id": str(job_id), "asset_id": str(asset_id), "machine_status": asset["status"]},
        ))
    return {"asset_id": asset_id, **values, "manual_approved": True}


def _filename_part(value: str) -> str:
    return re.sub(r"[\W.-]+", "_", value, flags=re.UNICODE).strip("_.")[:96] or "item"


@router.post("/{job_id}/export")
async def export_images(
    job_id: UUID, payload: ExportRequest,
    principal: tuple[User, Tenant] = Depends(get_current_principal),
    store: JobStore = Depends(get_job_store),
):
    user, tenant = principal
    check_role(user, "admin", "operator", "reviewer")
    async with store.engine.connect() as connection:
        job = await _job(connection, tenant.tenant_id, job_id)
        rows = (await connection.execute(select(
            assets, reviews.c.decision, reviews.c.final, reviews.c.reasons,
        ).select_from(assets.outerjoin(reviews, assets.c.asset_id == reviews.c.asset_id)).where(
            assets.c.job_id == job_id,
        ).order_by(assets.c.created_at.desc(), assets.c.asset_id.desc()))).mappings().all()
    by_slot: dict[tuple[str, str, str], list] = {}
    for row in rows:
        by_slot.setdefault((row["sku_id"], row["output_type"], row["platform"]), []).append(row)
    planned = [
        (sku["sku_id"], output, platform)
        for sku in job["input_data"].get("skus", [])
        if not payload.sku_ids or sku["sku_id"] in payload.sku_ids
        for output, platform in generation_slots(
            sku.get("target_platforms", []), sku.get("output_types", []), sku.get("skipped_image_slots", []),
        )
        if not payload.platforms or platform.split(":", 1)[0] in payload.platforms
    ]
    if not planned or len(planned) > MAX_EXPORT_SLOTS:
        raise HTTPException(status_code=422, detail=f"请选择 1 至 {MAX_EXPORT_SLOTS} 个有效图位")

    export_id = uuid4()
    manifest = {"export_id": str(export_id), "job_id": str(job_id), "files": [], "missing": []}
    storage = get_storage()
    own_prefix = f"assets/{tenant.tenant_id}/{job_id}/"
    public_prefix = (storage.public_base_url or "/api/v1/files") + "/"
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        total_bytes = 0
        with ZipFile(archive, "w", compression=ZIP_STORED) as zip_file:
            for sku_id, output, platform in planned:
                slot = {"sku_id": sku_id, "output_type": output, "platform": platform}
                versions = by_slot.get((sku_id, output, platform), [])
                final = next((row for row in versions if row["final"] and row["decision"] == "approved"), None)
                if final is None:
                    reason = next(("需要补图" for row in versions if row["status"] == "failed"), "尚无人工定稿")
                    if any(row["status"] == "success" for row in versions):
                        reason = "尚无人工定稿"
                    manifest["missing"].append({**slot, "reason": reason})
                    continue
                file_path = final["file_path"] or ""
                object_key = file_path.removeprefix(public_prefix) if file_path.startswith(public_prefix) else ""
                if not object_key.startswith(own_prefix):
                    manifest["missing"].append({**slot, "reason": "定稿文件不可读取"})
                    continue
                try:
                    data = await storage.get_internal(object_key, max_bytes=MAX_EXPORT_BYTES - total_bytes)
                except ObjectTooLargeError as exc:
                    raise HTTPException(status_code=413, detail="交付文件超过 256 MB，请按 SKU 或平台拆分导出") from exc
                if not data:
                    manifest["missing"].append({**slot, "reason": "定稿文件缺失"})
                    continue
                total_bytes += len(data)
                platform_name, _, variant = platform.partition(":")
                name = f"{_filename_part(sku_id)}/{_filename_part(platform_name)}/{_filename_part(variant or output)}-{final['asset_id'].hex[:8]}{PurePosixPath(object_key).suffix.lower()}"
                zip_file.writestr(name, data)
                manifest["files"].append({**slot, "asset_id": str(final["asset_id"]), "file": name})
            if manifest["missing"] and not payload.allow_partial:
                raise HTTPException(status_code=409, detail={"msg": f"仍有 {len(manifest['missing'])} 个图位缺失定稿，补齐或选择部分导出", "missing": manifest["missing"]})
            zip_file.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        async with store.engine.begin() as connection:
            await connection.execute(audit.insert().values(
                user_id=user.user_id, tenant_id=tenant.tenant_id, action="task_export",
                metadata={"job_id": str(job_id), "export_id": str(export_id), "files": len(manifest["files"]),
                          "missing": len(manifest["missing"]), "sku_ids": payload.sku_ids, "platforms": payload.platforms},
            ))
        archive.seek(0)
    except BaseException:
        archive.close()
        raise
    return StreamingResponse(
        iter(lambda: archive.read(1024 * 1024), b""), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="mediaforge-{export_id}.zip"'},
        background=BackgroundTask(archive.close),
    )

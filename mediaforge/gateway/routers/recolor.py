import json
from tempfile import SpooledTemporaryFile
from typing import Annotated
from uuid import UUID
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from mediaforge.db.engine import get_engine
from mediaforge.db.recolor_store import (
    RecolorError,
    RecolorStore,
    approved_trial,
    delivery_missing_files,
    delivery_selection,
    delivery_slot,
)
from mediaforge.gateway.dependencies import check_role, get_current_principal
from mediaforge.models.recolor import (
    EntryId,
    RecolorCreate,
    RecolorExport,
    RecolorLibraryImport,
    RecolorRedo,
    RecolorReview,
    RecolorSelection,
)
from mediaforge.models.tenant import Tenant
from mediaforge.models.user import User
from mediaforge.orchestrator.recolor import create_job, create_request_digest, workspace_file_url
from mediaforge.storage import get_storage

router = APIRouter(prefix="/api/v1/recolor", tags=["recolor"])
Principal = Annotated[tuple[User, Tenant], Depends(get_current_principal)]
Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[a-zA-Z0-9._:-]{1,128}$")]
MAX_EXPORT_BYTES = 256 * 1024 * 1024


def get_recolor_store() -> RecolorStore:
    return RecolorStore(get_engine())


Store = Annotated[RecolorStore, Depends(get_recolor_store)]


def _job_view(row):
    snapshot = dict(row["snapshot"])
    snapshot["slots"] = [
        {
            **slot,
            "source_url": slot.get("source_url") or workspace_file_url(slot["source_file_path"]),
        }
        if slot.get("source_file_path")
        else slot
        for slot in snapshot["slots"]
    ]
    return {
        "id": row["id"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "snapshot": snapshot,
    }


def _version_view(row):
    return {
        **{key: value for key, value in row.items() if key not in ("file_key", "lease_until")},
        "file_url": workspace_file_url(row["file_key"]) if row["file_key"] else None,
        "quality_check": "manual_review_required" if row["status"] == "ready" else None,
    }


def _http_error(error):
    return HTTPException(error.status, detail=error.detail)


@router.post("/jobs", status_code=201)
async def submit(payload: RecolorCreate, principal: Principal, store: Store, key: Key):
    user, tenant = principal
    check_role(user, "admin", "operator")
    try:
        # Replay must remain available even if the original storage is unavailable.
        digest = create_request_digest(payload)
        job = await store.submission(tenant.tenant_id, key, digest)
        if job is None:
            job = await create_job(
                store, get_storage(), tenant.tenant_id, user.user_id, key, payload
            )
    except RecolorError as exc:
        raise _http_error(exc) from exc
    return _job_view(job)


@router.get("/jobs")
async def list_jobs(
    principal: Principal,
    store: Store,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    _, tenant = principal
    rows = await store.list_jobs(tenant.tenant_id, offset, limit)
    return {
        "items": [
            {"id": row["id"], "created_at": row["created_at"], "name": row["snapshot"]["name"]}
            for row in rows
        ]
    }


@router.get("/jobs/{job_id}")
async def detail(job_id: UUID, principal: Principal, store: Store):
    _, tenant = principal
    try:
        job, rows = await store.detail(tenant.tenant_id, job_id)
    except RecolorError as exc:
        raise _http_error(exc) from exc
    gates = {}
    for color in job["snapshot"]["colors"]:
        trial = approved_trial(job["snapshot"], rows, color["id"])
        gates[color["id"]] = trial["id"] if trial else None
    delivery, _ = delivery_selection(job["snapshot"], rows, RecolorSelection())
    return {
        **_job_view(job),
        "approved_trials": gates,
        "delivery_version_ids": [row["id"] for row in delivery],
        "versions": [_version_view(row) for row in rows],
    }


async def _mutate(store, principal, job_id, key, action, payload, subject=None):
    user, tenant = principal
    try:
        return await store.mutate(
            tenant.tenant_id, job_id, user.user_id, key, action, payload, subject=subject
        )
    except RecolorError as exc:
        raise _http_error(exc) from exc


@router.post("/jobs/{job_id}/colors/{color_id}/trial", status_code=202)
async def enqueue_trial(
    job_id: UUID, color_id: EntryId, principal: Principal, store: Store, key: Key
):
    check_role(principal[0], "admin", "operator")
    return await _mutate(store, principal, job_id, key, "trial", {}, color_id)


@router.post("/jobs/{job_id}/generate", status_code=202)
async def enqueue_batch(
    job_id: UUID, payload: RecolorSelection, principal: Principal, store: Store, key: Key
):
    check_role(principal[0], "admin", "operator")
    return await _mutate(store, principal, job_id, key, "batch", payload.model_dump(mode="json"))


@router.post("/jobs/{job_id}/versions/{version_id}/redo", status_code=202)
async def enqueue_redo(
    job_id: UUID,
    version_id: UUID,
    payload: RecolorRedo,
    principal: Principal,
    store: Store,
    key: Key,
):
    check_role(principal[0], "admin", "operator")
    return await _mutate(
        store, principal, job_id, key, "redo", payload.model_dump(mode="json"), str(version_id)
    )


@router.put("/jobs/{job_id}/versions/{version_id}/review")
async def review(
    job_id: UUID,
    version_id: UUID,
    payload: RecolorReview,
    principal: Principal,
    store: Store,
    key: Key,
):
    check_role(principal[0], "admin", "reviewer")
    return await _mutate(
        store, principal, job_id, key, "review", payload.model_dump(mode="json"), str(version_id)
    )


@router.post("/jobs/{job_id}/library-import")
async def import_gallery(
    job_id: UUID, payload: RecolorLibraryImport, principal: Principal, store: Store, key: Key
):
    check_role(principal[0], "admin", "operator", "reviewer")
    return await _mutate(
        store, principal, job_id, key, "import", payload.model_dump(mode="json", exclude_none=True)
    )


@router.post("/jobs/{job_id}/export")
async def export(job_id: UUID, payload: RecolorExport, principal: Principal, store: Store):
    user, tenant = principal
    check_role(user, "admin", "operator", "reviewer")
    try:
        job, rows = await store.detail(tenant.tenant_id, job_id)
        final, missing = delivery_selection(
            job["snapshot"], rows, payload, expected_version_ids=payload.expected_version_ids
        )
    except RecolorError as exc:
        raise _http_error(exc) from exc
    if not final or (missing and not payload.allow_partial):
        raise HTTPException(409, detail={"msg": "所选图位尚未定稿", "missing": missing})
    manifest = {"job_id": str(job_id), "files": [], "missing": missing}
    archive = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        storage = get_storage()
        total = 0
        with ZipFile(archive, "w", compression=ZIP_STORED) as output:
            for row in final:
                slot = {
                    **delivery_slot(job["snapshot"], row["color_id"], row["slot_id"]),
                    "version_id": str(row["id"]),
                    "version": row["version"],
                    "source": "实拍" if row["kind"] == "photo" else "复色生成",
                    "trial_version_id": str(
                        row["id"] if row["kind"] == "trial" else row["trial_version_id"]
                    )
                    if row["kind"] == "trial" or row["trial_version_id"]
                    else None,
                }
                data = await storage.get_internal(row["file_key"])
                if not data:
                    missing.append({**slot, "reason": "file_missing"})
                    continue
                total += len(data)
                if total > MAX_EXPORT_BYTES:
                    raise HTTPException(413, detail="导出超过 256 MB，请按颜色或图位拆分")
                name = f"{row['color_id']}/{row['slot_id']}-v{row['version']}-{row['id'].hex}.png"
                output.writestr(name, data)
                manifest["files"].append({**slot, "file": name})
            if not manifest["files"] or (missing and not payload.allow_partial):
                code = "recolor_partial_available" if manifest["files"] else "recolor_files_missing"
                raise HTTPException(
                    409,
                    detail=delivery_missing_files(
                        missing, message="定稿文件不可用", code=code
                    ),
                )
            output.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        archive.seek(0)
    except BaseException:
        archive.close()
        raise
    return StreamingResponse(
        iter(lambda: archive.read(1024 * 1024), b""),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="recolor-{job_id}.zip"'},
        background=BackgroundTask(archive.close),
    )

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import JSON, String, cast, func, literal, select, union_all

from mediaforge.db.engine import get_engine
from mediaforge.db.tables import (
    AssetReviewTable,
    AssetStatus,
    AssetTable,
    JobTable,
    RecolorJobTable,
    RecolorVersionTable,
)
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.models.job import OutputType
from mediaforge.models.tenant import Tenant

router = APIRouter(prefix="/api/v1/gallery", tags=["gallery"])
TenantDep = Annotated[Tenant, Depends(get_tenant_only)]
MAX_PAGE_SIZE = 100


def get_gallery_engine():
    return get_engine()


ITEM_COLUMNS = (
    "id",
    "kind",
    "job_id",
    "sku_id",
    "output_type",
    "platform",
    "file_url",
    "created_at",
    "review_status",
    "is_final",
    "color_name",
    "snapshot",
)


def _items_query(tenant_id, kind: str, query: str):
    assets = AssetTable.__table__
    reviews = AssetReviewTable.__table__
    jobs = JobTable.__table__
    recolor_jobs = RecolorJobTable.__table__
    recolor_versions = RecolorVersionTable.__table__
    pattern = f"%{query}%"

    generated = (
        select(
            assets.c.asset_id.label("id"),
            literal("generated", type_=String()).label("kind"),
            assets.c.job_id.label("job_id"),
            assets.c.sku_id.label("sku_id"),
            assets.c.output_type.label("output_type"),
            assets.c.platform.label("platform"),
            assets.c.file_path.label("file_url"),
            assets.c.created_at.label("created_at"),
            reviews.c.decision.label("review_status"),
            func.coalesce(reviews.c.final, False).label("is_final"),
            literal(None, type_=String()).label("color_name"),
            literal(None, type_=JSON()).label("snapshot"),
        )
        .select_from(
            assets.join(jobs, jobs.c.job_id == assets.c.job_id).outerjoin(
                reviews, reviews.c.asset_id == assets.c.asset_id
            )
        )
        .where(
            assets.c.tenant_id == tenant_id,
            jobs.c.tenant_id == tenant_id,
            jobs.c.source != "demo",
            assets.c.status == AssetStatus.success,
            assets.c.file_path.is_not(None),
            assets.c.output_type.in_([item.value for item in OutputType]),
        )
    )
    recolor = (
        select(
            recolor_versions.c.id.label("id"),
            literal("recolor", type_=String()).label("kind"),
            recolor_versions.c.job_id.label("job_id"),
            recolor_jobs.c.snapshot["source_sku_id"].as_string().label("sku_id"),
            (
                recolor_versions.c.kind
                + literal(":", type_=String())
                + recolor_versions.c.color_id
                + literal(":", type_=String())
                + recolor_versions.c.slot_id
            ).label("output_type"),
            literal(None, type_=String()).label("platform"),
            recolor_versions.c.file_key.label("file_url"),
            recolor_versions.c.created_at.label("created_at"),
            recolor_versions.c.review["decision"].as_string().label("review_status"),
            recolor_versions.c.is_final.label("is_final"),
            literal(None, type_=String()).label("color_name"),
            recolor_jobs.c.snapshot.label("snapshot"),
        )
        .select_from(
            recolor_versions.join(recolor_jobs, recolor_jobs.c.id == recolor_versions.c.job_id)
        )
        .where(
            recolor_jobs.c.tenant_id == tenant_id,
            recolor_versions.c.kind.in_(["image", "trial"]),
            recolor_versions.c.status == "ready",
            recolor_versions.c.file_key.is_not(None),
        )
    )
    combined = (
        generated
        if kind == "generated"
        else recolor
        if kind == "recolor"
        else union_all(generated, recolor)
    ).subquery()
    query_stmt = select(*(combined.c[name] for name in ITEM_COLUMNS))
    if query:
        query_stmt = query_stmt.where(
            cast(combined.c.sku_id, String).ilike(pattern)
            | cast(combined.c.job_id, String).ilike(pattern)
            | combined.c.output_type.ilike(pattern)
        )
    return query_stmt


def _decorate(row) -> dict:
    result = dict(row)
    if result["kind"] == "recolor":
        snapshot = result.pop("snapshot")
        version_kind, color_id, slot_id = result["output_type"].split(":", 2)
        color = next((item for item in snapshot["colors"] if item["id"] == color_id), None)
        slot = next((item for item in snapshot["slots"] if item["id"] == slot_id), None)
        result["color_name"] = color["name"] if color else None
        label = "复色试色" if version_kind == "trial" else "复色生成"
        result["output_type"] = f"{label} · {slot['name']}"
        result["file_url"] = f"/api/v1/files/{result['file_url']}"
    else:
        result.pop("snapshot", None)
    return result


@router.get("")
async def list_gallery(
    tenant: TenantDep,
    engine=Depends(get_gallery_engine),
    offset: int = Query(0, ge=0),
    limit: int = Query(24, ge=1, le=MAX_PAGE_SIZE),
    q: str = Query("", max_length=120),
    kind: Literal["all", "generated", "recolor"] = "all",
):
    query = _items_query(tenant.tenant_id, kind, q.strip())
    async with engine.connect() as connection:
        rows = (
            (
                await connection.execute(
                    query.order_by(query.selected_columns.created_at.desc().nulls_last())
                    .offset(offset)
                    .limit(limit + 1)
                )
            )
            .mappings()
            .all()
        )
    return {"items": [_decorate(row) for row in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/jobs/{job_id}")
async def gallery_job_assets(
    job_id: UUID,
    tenant: TenantDep,
    engine=Depends(get_gallery_engine),
    sku_id: str = Query(..., min_length=1, max_length=255),
):
    assets = AssetTable.__table__
    jobs = JobTable.__table__
    reviews = AssetReviewTable.__table__
    async with engine.connect() as connection:
        rows = (
            (
                await connection.execute(
                    select(
                        assets.c.asset_id.label("id"),
                        literal("generated", type_=String()).label("kind"),
                        assets.c.job_id.label("job_id"),
                        assets.c.sku_id.label("sku_id"),
                        assets.c.output_type.label("output_type"),
                        assets.c.platform.label("platform"),
                        assets.c.file_path.label("file_url"),
                        assets.c.created_at.label("created_at"),
                        reviews.c.decision.label("review_status"),
                        func.coalesce(reviews.c.final, False).label("is_final"),
                        literal(None, type_=String()).label("color_name"),
                    )
                    .select_from(
                        assets.join(jobs, jobs.c.job_id == assets.c.job_id).outerjoin(
                            reviews, reviews.c.asset_id == assets.c.asset_id
                        )
                    )
                    .where(
                        assets.c.tenant_id == tenant.tenant_id,
                        jobs.c.tenant_id == tenant.tenant_id,
                        jobs.c.job_id == job_id,
                        jobs.c.source != "demo",
                        assets.c.sku_id == sku_id,
                        assets.c.status == AssetStatus.success,
                        assets.c.file_path.is_not(None),
                        assets.c.output_type.in_([item.value for item in OutputType]),
                    )
                    .order_by(assets.c.created_at, assets.c.asset_id)
                )
            )
            .mappings()
            .all()
        )
    return {
        "items": [
            {
                **dict(row),
            }
            for row in rows
        ]
    }

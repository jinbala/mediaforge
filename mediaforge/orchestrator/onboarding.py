from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID, uuid5

from PIL import Image, ImageDraw
from sqlalchemy.dialects.postgresql import insert

from mediaforge.db.job_store import JobStore
from mediaforge.db.tables import AssetStatus, AssetTable, JobItemTable, JobTable
from mediaforge.models.job import BatchSubmitPayload, SkuInput
from mediaforge.storage import get_storage


def _sample_image(background: str, fabric: str) -> bytes:
    image = Image.new("RGB", (768, 768), background)
    draw = ImageDraw.Draw(image)
    draw.polygon(
        [(230, 196), (316, 154), (452, 154), (538, 196), (618, 334), (524, 392),
         (503, 350), (503, 600), (265, 600), (265, 350), (244, 392), (150, 334)],
        fill=fabric, outline="#152934", width=5,
    )
    draw.arc((316, 112, 452, 222), 4, 176, fill="#dceaf0", width=8)
    draw.rectangle((408, 280, 462, 337), outline="#dceaf0", width=5)
    draw.line(((415, 298), (455, 298)), fill="#dceaf0", width=4)
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


async def open_review_sample(store: JobStore, tenant_id: UUID, user_id: UUID) -> str:
    """Provision one synthetic, completed task. No broker or model calls are made."""
    key = f"review-sample:v1:{user_id}"
    existing = await store.get_job_by_idempotency(str(tenant_id), key)
    if existing:
        return str(existing["job_id"])
    job_id = uuid5(tenant_id, key)
    storage = get_storage()
    original = await storage.save_upload(
        str(tenant_id), str(uuid5(job_id, "original")), _sample_image("#ebeff1", "#245267"), "png",
    )
    sku = SkuInput(
        sku_id="DEMO-TEE-01", product_name="免计费示例 · 合成口袋 T 恤", category="apparel",
        product_image_url=original, target_platforms=["amazon"], output_types=["main_image"],
        reference_mode="none", quality_retries=0, must_preserve="核对深蓝颜色、圆领轮廓和胸前口袋走线。",
    )
    payload = BatchSubmitPayload(skus=[sku])
    variants = [("color-changed", "#854635"), ("color-preserved", "#245267")]
    assets = []
    now = datetime.now(timezone.utc)
    for variant, color in variants:
        asset_id = uuid5(job_id, variant)
        path = await storage.save_asset(
            str(tenant_id), str(job_id), str(asset_id), _sample_image("white", color),
        )
        assets.append({
            "asset_id": asset_id, "job_id": job_id, "tenant_id": tenant_id, "sku_id": sku.sku_id,
            "output_type": "main_image", "platform": "amazon", "model_used": "local-review-sample",
            "file_path": path, "status": AssetStatus.success, "created_at": datetime.now(timezone.utc),
        })
    job = JobTable.__table__
    async with store.engine.begin() as connection:
        created = (await connection.execute(insert(job).values(
            job_id=job_id, tenant_id=tenant_id, created_by=user_id, source="demo", idempotency_key=key,
            status="done", total_skus=1, done_skus=1, input_data=payload.model_dump(mode="json"),
            created_at=now, started_at=now, finished_at=now,
        ).on_conflict_do_nothing(index_elements=[job.c.job_id]).returning(job.c.job_id))).scalar_one_or_none()
        if created:
            await connection.execute(JobItemTable.__table__.insert().values(
                job_id=job_id, sku_id=sku.sku_id, status="done", completed_assets=1, updated_at=now,
            ))
            await connection.execute(AssetTable.__table__.insert(), assets)
    return str(job_id)

import asyncio
import re
from dataclasses import dataclass
from io import BytesIO
from uuid import UUID

from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image
from sqlalchemy import select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncEngine

from mediaforge.db.recolor_store import RecolorError
from mediaforge.db.tables import AssetStatus, AssetTable, JobTable
from mediaforge.orchestrator.recolor import MAX_IMAGE_BYTES, asset_object_key, inspect_image
from mediaforge.storage import MinioStorage

GALLERY_REFERENCE_UNAVAILABLE = "图库参考图不可用，请重新选择当前工作区的图库图片"


@dataclass(frozen=True)
class GalleryReference:
    data: bytes
    source_job_id: UUID
    source_output_type: str
    source_platform: str | None


async def find_gallery_reference_asset(
    engine: AsyncEngine, tenant_id: UUID, asset_id: UUID,
) -> RowMapping | None:
    assets = AssetTable.__table__
    jobs = JobTable.__table__
    query = (
        select(assets.c.job_id, assets.c.output_type, assets.c.platform, assets.c.file_path)
        .join(jobs, jobs.c.job_id == assets.c.job_id)
        .where(
            assets.c.asset_id == asset_id,
            assets.c.tenant_id == tenant_id,
            jobs.c.tenant_id == tenant_id,
            jobs.c.source != "demo",
            assets.c.status == AssetStatus.success,
            assets.c.output_type.in_(("main_image", "detail_page")),
            assets.c.file_path.is_not(None),
        )
    )
    async with engine.connect() as conn:
        return (await conn.execute(query)).mappings().one_or_none()


def _validate_static_image(data: bytes) -> None:
    inspect_image(data)
    with Image.open(BytesIO(data)) as image:
        image.load()


async def load_gallery_reference(
    engine: AsyncEngine,
    storage: MinioStorage,
    tenant_id: UUID,
    asset_id: UUID,
) -> GalleryReference:
    source = await find_gallery_reference_asset(engine, tenant_id, asset_id)
    if source is None:
        raise ValueError(GALLERY_REFERENCE_UNAVAILABLE)

    source_job_id = source["job_id"]
    try:
        key = asset_object_key(storage, source["file_path"])
        if not key.startswith(f"assets/{tenant_id}/{source_job_id}/") or not re.fullmatch(
            r"[a-zA-Z0-9_./-]+", key,
        ):
            raise ValueError(GALLERY_REFERENCE_UNAVAILABLE)
        data = await storage.get_internal(key, max_bytes=MAX_IMAGE_BYTES)
        if data is None:
            raise ValueError(GALLERY_REFERENCE_UNAVAILABLE)
        await asyncio.to_thread(_validate_static_image, data)
    except (
        RecolorError, BotoCoreError, ClientError, ValueError, OSError, SyntaxError,
        Image.DecompressionBombError,
    ) as exc:
        raise ValueError(GALLERY_REFERENCE_UNAVAILABLE) from exc

    return GalleryReference(data, source_job_id, source["output_type"], source["platform"])

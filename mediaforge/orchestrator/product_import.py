from base64 import b64encode
from io import BytesIO

from loguru import logger
from PIL import Image
from sqlalchemy import select

from mediaforge.db import product_import_store as store
from mediaforge.db.engine import get_session
from mediaforge.db.tables import ProductTable
from mediaforge.rag.ingest import embed_and_upsert
from mediaforge.storage import get_storage
from mediaforge.workers.image.amazon_reference import load_amazon_reference


def _image_extension(content: bytes) -> str:
    with Image.open(BytesIO(content)) as image:
        return {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}[image.format]


async def _process_row(claim: dict) -> None:
    tenant = str(claim["tenant_id"])
    sku = claim["sku"]
    inputs = dict(claim["inputs"])
    files = inputs.pop("_staged_photos", [])
    amazon_photos = inputs.pop("_amazon_photos", [])
    photos = amazon_photos or files
    stored = dict(claim["stored_images"])
    cover = str(inputs.get("image_url") or "").strip()
    source = cover
    storage = get_storage()
    cover_key = f"internal/product-imports/{tenant}/{claim['batch_id']}/{sku}-cover"
    try:
        for index, photo in enumerate(photos):
            key = str(index)
            if key in stored:
                continue
            if amazon_photos:
                content = await load_amazon_reference(photo)
                ext = _image_extension(content)
                if index == 0:
                    await storage.put_internal(cover_key, content)
            else:
                content = await storage.get_internal(photo["key"])
                if content is None:
                    raise FileNotFoundError("staged product photo missing")
                ext = photo["ext"]
            stored[key] = await storage.save_rag_product_image(
                tenant, sku, content, ext,
                gallery_photo=index > 0, immutable_cover=index == 0,
            )
            if not await store.save_progress(claim, stored):
                return
        if photos:
            cover = stored["0"]
            content = await storage.get_internal(cover_key if amazon_photos else files[0]["key"])
            if content is None:
                raise FileNotFoundError("staged cover missing")
            ext = _image_extension(content) if amazon_photos else files[0]["ext"]
            mime = ext.strip(".").lower()
            source = f"data:image/{'jpeg' if mime == 'jpg' else mime};base64,{b64encode(content).decode()}"
        elif cover and not cover.startswith("data:"):
            stored.setdefault("0", cover)
    except Exception as exc:
        logger.warning("Product import {} row {} could not save photos ({})", claim["batch_id"], sku, type(exc).__name__)
        photo_issue = "Amazon 图片仍有缺项" if amazon_photos else "商品照片仍有缺项"
        await store.save_progress(
            claim, stored, status="storage_failed",
            issue=f"{photo_issue}，已保留 {len(stored)} 个图片位置。请重试或重新导入此 SKU。",
        )
        return

    gallery = list(dict.fromkeys(stored[str(index)] for index in range(1, len(photos))))
    try:
        await embed_and_upsert(
            [inputs], tenant_id=tenant, require_image=True,
            prepared_images={sku: (source, cover, gallery)},
        )
        async with get_session() as session:
            status = await session.scalar(select(ProductTable.index_status).where(
                ProductTable.document_id == f"{tenant}:{sku}",
            ))
        if status != "indexed":
            raise ValueError("product index incomplete")
    except Exception as exc:
        logger.warning("Product import {} row {} could not index ({})", claim["batch_id"], sku, type(exc).__name__)
        await store.save_progress(claim, stored, status="index_failed", issue="商品图片已保留，检索索引待重试。")
        return
    await store.save_progress(claim, stored, status="complete")


async def process_import_rows(max_rows: int = 20) -> int:
    for index in range(max_rows):
        claim = await store.claim_row()
        if claim is None:
            return index
        if claim:
            await _process_row(claim)
    return max_rows

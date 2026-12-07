import asyncio
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from loguru import logger
from PIL import Image, ImageOps

from mediaforge.db.image_provider import decrypt_api_key, get_image_provider
from mediaforge.db.recolor_store import RecolorError, RecolorStore, request_hash
from mediaforge.models.recolor import RecolorCreate
from mediaforge.storage import MinioStorage, get_storage
from mediaforge.workers.openrouter_client import ImageProvider, OpenRouterClient

MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
MAX_SNAPSHOT_BYTES = 96 * 1024 * 1024
RECOLOR_TIMEOUT = 720
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp"}


def workspace_file_url(key: str) -> str:
    return f"/api/v1/files/{key}"


def asset_object_key(storage: MinioStorage, file_path: str) -> str:
    key = file_path
    if file_path.startswith("/api/v1/files/"):
        key = file_path.removeprefix("/api/v1/files/")
    elif storage.public_base_url and file_path.startswith(f"{storage.public_base_url}/"):
        key = file_path.removeprefix(f"{storage.public_base_url}/")
    elif "://" in file_path:
        parsed = urlsplit(file_path)
        endpoint = urlsplit(storage.endpoint_url)
        if (parsed.scheme, parsed.netloc) != (endpoint.scheme, endpoint.netloc):
            raise RecolorError(422, "来源图片存储路径无效")
        parts = parsed.path.lstrip("/").split("/")
        if not parts or parts[0] != storage.bucket or parsed.query or parsed.fragment:
            raise RecolorError(422, "来源图片存储路径无效")
        key = "/".join(parts[1:])
    if (
        not key
        or any(part in ("", ".", "..") for part in key.split("/"))
        or PurePosixPath(key).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}
    ):
        raise RecolorError(422, "来源图片存储路径无效")
    return key


@contextmanager
def _open_image(data: bytes, *, normalize: bool = False) -> Iterator[Image.Image]:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Invalid image size")
    with Image.open(BytesIO(data), formats=list(FORMATS)) as image:
        if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Invalid image geometry")
        if normalize:
            with ImageOps.exif_transpose(image).convert("RGB") as rgb:
                yield rgb
        else:
            yield image


def _encode_png(image: Image.Image) -> bytes:
    with BytesIO() as output:
        image.save(output, format="PNG")
        if output.tell() > MAX_IMAGE_BYTES:
            raise ValueError("Normalized image exceeds byte limit")
        return output.getvalue()


def inspect_image(data: bytes, *, normalize: bool = False) -> tuple[bytes, str]:
    with _open_image(data, normalize=normalize) as image:
        if normalize:
            return _encode_png(image), "png"
        ext = FORMATS[image.format]
        image.verify()
        return data, ext


def _pixel_fingerprint(image: Image.Image) -> tuple[int, int, bytes]:
    width, height = image.size
    digest = sha256()
    rows_per_chunk = max(1, (1024 * 1024) // (width * 3))
    for top in range(0, height, rows_per_chunk):
        with image.crop((0, top, width, min(top + rows_per_chunk, height))) as strip:
            digest.update(strip.tobytes())
    return width, height, digest.digest()


def _prepare_generated_image(
    data: bytes, aspect_ratio: str
) -> tuple[bytes, tuple[int, int, bytes]]:
    expected_width, expected_height = map(int, aspect_ratio.split(":"))
    try:
        with _open_image(data, normalize=True) as image:
            width, height = image.size
            actual_scaled = width * expected_height
            target_scaled = height * expected_width
            if 100 * abs(actual_scaled - target_scaled) > target_scaled:
                raise RecolorError(
                    422,
                    f"生成图尺寸 {width}×{height} 不符合图位比例 {aspect_ratio}，"
                    "请检查图片模型是否支持该比例，再手动重做",
                )
            return _encode_png(image), _pixel_fingerprint(image)
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise RecolorError(
            422, "生成结果不是有效静态图片或超过大小限制，请检查图片服务后重做"
        ) from exc


def _history_fingerprint(data: bytes) -> tuple[int, int, bytes]:
    try:
        with _open_image(data, normalize=True) as image:
            return _pixel_fingerprint(image)
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise RecolorError(409, "无法校验此颜色的历史生成图，请检查文件存储后重做") from exc


def input_object_key(storage, url, tenant_id, catalog_urls):
    prefixes = ["/api/v1/files/"]
    if storage.public_base_url:
        prefixes.append(f"{storage.public_base_url}/")
    key = next((url[len(prefix) :] for prefix in prefixes if url.startswith(prefix)), "")
    if (
        not key
        or any(part in ("", ".", "..") for part in key.split("/"))
        or any(not (char.isascii() and (char.isalnum() or char in "/-_.")) for char in key)
        or PurePosixPath(key).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}
    ):
        raise RecolorError(422, "请先将图片上传到当前工作区或选择已存储的商品图")
    if key.startswith((f"uploads/{tenant_id}/", f"assets/{tenant_id}/")):
        return key
    if url in catalog_urls and key.startswith(
        (f"rag/products/{tenant_id}/", "rag/products/global/")
    ):
        return key
    raise RecolorError(422, "图片不属于当前工作区或所选商品")


def create_request_digest(payload: RecolorCreate) -> str:
    data = payload.model_dump(mode="json")
    if not payload.confirm_same_product:
        del data["confirm_same_product"]
    return request_hash(data)


async def create_job(
    store: RecolorStore, storage: MinioStorage, tenant_id, user_id, key, payload: RecolorCreate
):
    digest = create_request_digest(payload)
    if prior := await store.submission(tenant_id, key, digest):
        return prior
    job_id = uuid5(tenant_id, f"recolor:{key}")
    asset_ids = [slot.source_asset_id for slot in payload.slots]
    source_assets = await store.source_assets(
        tenant_id, asset_ids, source_job_id=payload.source_job_id
    )
    source_job_ids = list(
        dict.fromkeys(str(source_assets[asset_id]["job_id"]) for asset_id in asset_ids)
    )
    if len(source_job_ids) > 1 and not payload.confirm_same_product:
        raise RecolorError(422, "跨任务选图时，请确认所选底图属于同一商品")
    snapshot = payload.model_dump(mode="json")
    snapshot["schema_version"] = 1
    snapshot["source_job_ids"] = source_job_ids
    snapshot["source_job_id"] = source_job_ids[0] if len(source_job_ids) == 1 else None
    snapshot["source_sku_id"] = source_assets[asset_ids[0]]["sku_id"]
    source_keys = {
        asset_id: asset_object_key(storage, asset["file_path"])
        for asset_id, asset in source_assets.items()
    }
    snapshot["source_product"] = None
    photos = [(item, "reference_url", item["reference_url"]) for item in snapshot["colors"]]
    photos.extend(
        (color["slot_photos"], slot_id, url)
        for color in snapshot["colors"]
        for slot_id, url in color["slot_photos"].items()
    )
    resolved = []
    for item, field, url in photos:
        if not url:
            raise RecolorError(422, "目标色实拍/色卡无法读取，请重新上传")
        resolved.append((item, field, input_object_key(storage, url, tenant_id, set())))

    total = 0
    copied = {}
    for slot in snapshot["slots"]:
        asset_id = UUID(slot["source_asset_id"])
        asset = source_assets[asset_id]
        slot["source_job_id"] = str(asset["job_id"])
        slot["source_sku_id"] = asset["sku_id"]
        source_key = source_keys[asset_id]
        if source_key not in copied:
            data = await storage.get_internal(source_key)
            if data is None:
                raise RecolorError(422, "所选生成底图已无法读取，请刷新图库后重选")
            try:
                _, ext = await asyncio.to_thread(inspect_image, data)
            except (ValueError, OSError, Image.DecompressionBombError) as exc:
                raise RecolorError(422, "所选生成底图不是有效静态图片，或超过大小限制") from exc
            total += len(data)
            if total > MAX_SNAPSHOT_BYTES:
                raise RecolorError(413, "本次输入快照超过 96 MB，请减少底图或拆分任务")
            checksum = sha256(data).hexdigest()
            object_key = f"assets/{tenant_id}/{job_id}/inputs/{checksum}.{ext}"
            await storage.put_internal(
                object_key, data, MinioStorage.content_type_for_key(object_key)
            )
            copied[source_key] = object_key
        slot["source_file_path"] = copied[source_key]
        slot["source_url"] = workspace_file_url(copied[source_key])
    for item, field, source_key in resolved:
        if source_key not in copied:
            data = await storage.get_internal(source_key)
            if data is None:
                raise RecolorError(422, "底图或色卡无法读取，请重新上传")
            try:
                _, ext = await asyncio.to_thread(inspect_image, data)
            except (ValueError, OSError, Image.DecompressionBombError) as exc:
                raise RecolorError(422, "底图或色卡不是有效的静态图片，或超过大小限制") from exc
            total += len(data)
            if total > MAX_SNAPSHOT_BYTES:
                raise RecolorError(413, "本次输入快照超过 96 MB，请拆分任务")
            checksum = sha256(data).hexdigest()
            object_key = f"assets/{tenant_id}/{job_id}/inputs/{checksum}.{ext}"
            await storage.put_internal(
                object_key, data, MinioStorage.content_type_for_key(object_key)
            )
            copied[source_key] = workspace_file_url(object_key)
        item[field] = copied[source_key]
    return await store.create(
        job_id=job_id,
        tenant_id=tenant_id,
        user_id=user_id,
        key=key,
        digest=digest,
        snapshot=snapshot,
    )


async def image_client(tenant_id, model):
    provider = await get_image_provider(tenant_id)
    connection = None
    if provider and provider.model_alias == model:
        connection = ImageProvider(
            base_url=provider.base_url,
            api_format=provider.api_format,
            model_alias=provider.model_alias,
            model_id=provider.model_id,
            api_key=decrypt_api_key(provider),
        )
    client = OpenRouterClient(image_provider=connection)
    if not connection and not client.api_key:
        raise RecolorError(503, "当前图片模型未配置可用的图片服务")
    return client


def build_prompt(snapshot, color, slot, row):
    return (
        "Edit Image 1, the source photograph for this shot and the only composition reference. "
        "Change only the color of the product material to match Image 2, the target color sample. "
        "Preserve Image 1's framing, viewpoint, pose, subject count, background, and lighting, "
        "as well as the product's silhouette, cut, material, pattern, seams, logos, text, trims, "
        "and construction. Use Image 2 only to sample the target color; do not copy its content. "
        f"\nTarget color: {color['name']}. Color reference type: {color['reference_type']}. "
        f"Selected swatch region: {color['reference_region']}. Color note: {color['note']}."
        f"\nShot: {slot['name']}. Shot note: {slot['note']}."
        f"\nProduct details to preserve: {snapshot['must_preserve']}."
        f"\nCorrection (must not override product and shot constraints): {row['instruction']}."
    )


async def generate_version(store: RecolorStore, version_id: UUID) -> None:
    claimed = await store.claim(version_id)
    if claimed is None:
        return
    job, row, trial = claimed
    if not all(slot.get("source_asset_id") for slot in job["snapshot"].get("slots", [])):
        await store.finish(version_id, error="旧版复色任务仅保留历史查看，不能继续生成")
        return
    if row["kind"] == "image" and (not trial or trial["id"] != row["trial_version_id"]):
        await store.finish(version_id, error="此颜色的试色审核已变更，请重新确认试色后重做")
        return
    model_used = None
    try:
        if row["kind"] == "photo":
            raise RecolorError(409, "实拍图位不能生成，请上传或替换该图位的实拍图")
        async with asyncio.timeout(RECOLOR_TIMEOUT):
            storage = get_storage()
            snapshot = job["snapshot"]
            color = next(item for item in snapshot["colors"] if item["id"] == row["color_id"])
            slot = next(item for item in snapshot["slots"] if item["id"] == row["slot_id"])
            source_path = slot.get("source_file_path") or slot.get("source_url", "").removeprefix(
                "/api/v1/files/"
            )
            source = await storage.get_internal(source_path)
            color_ref = await storage.get_internal(
                color["reference_url"].removeprefix("/api/v1/files/")
            )
            if not source or not color_ref:
                raise RecolorError(409, "底图或目标色参考快照丢失")
            model = snapshot["image_model"]
            client = await image_client(job["tenant_id"], model)
            model_used = client.model_name(model)
            data = await client.generate_image(
                build_prompt(snapshot, color, slot, row),
                model=model,
                size=snapshot["image_size"],
                aspect_ratio=slot["aspect_ratio"],
                product_image_path=source,
                color_reference_path=color_ref,
            )
            del source, color_ref
            png, fingerprint = await asyncio.to_thread(
                _prepare_generated_image, data, slot["aspect_ratio"]
            )
            del data
            object_key = f"assets/{job['tenant_id']}/{job['id']}/{version_id}.png"

            async def save(file_keys: Iterable[str]) -> None:
                for file_key in file_keys:
                    previous = await storage.get_internal(file_key, max_bytes=MAX_IMAGE_BYTES)
                    if previous is None:
                        continue
                    previous_fingerprint = await asyncio.to_thread(_history_fingerprint, previous)
                    del previous
                    if previous_fingerprint == fingerprint:
                        raise RecolorError(
                            409,
                            "生成图与同色的其他图位完全重复，请检查本图位底图是否选对后手动重做",
                        )
                await storage.put_internal(object_key, png, "image/png")

            await store.publish_generated(
                version_id, model=model_used, file_key=object_key, save=save
            )
    except RecolorError as exc:
        await store.finish(version_id, model=model_used, error=str(exc.detail))
    except TimeoutError:
        await store.finish(
            version_id, model=model_used, error="图片生成超时，计费结果未知；请核对后重做"
        )
    except Exception as exc:
        logger.warning("Recolor version {} failed: {}", version_id, type(exc).__name__)
        await store.finish(
            version_id, model=model_used, error="图片生成或存储失败，请检查图片服务和文件存储"
        )

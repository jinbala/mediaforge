from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, call
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from PIL import Image
from pydantic import ValidationError

from mediaforge.db.tables import AssetStatus, AssetTable, JobTable
from mediaforge.models.job import GenerationContext, SkuInput
from mediaforge.storage import MinioStorage
from mediaforge.workers.gallery_reference import MAX_IMAGE_BYTES, load_gallery_reference
from mediaforge.workers.image.detail_page import DetailPageWorker
from mediaforge.workers.image.main_image import MainImageWorker
from mediaforge.workers.image.pinduoduo_white_background import PinduoduoWhiteBackgroundWorker

TENANT, OTHER_TENANT, SOURCE_JOB, TARGET_JOB, ASSET = (uuid4() for _ in range(5))
SKU = "linen-trousers"
TARGET_SKU = "customer-new-product"
KEY = f"assets/{TENANT}/{SOURCE_JOB}/generated.png"


def png(*, animated=False):
    output = BytesIO()
    image = Image.new("RGB", (24, 24), "white")
    options = (
        {"save_all": True, "append_images": [Image.new("RGB", image.size, "blue")]}
        if animated else {}
    )
    image.save(output, "PNG", **options)
    return output.getvalue()


async def seed_reference(engine, *, job_tenant=TENANT, job_source="batch", **asset_overrides):
    async with engine.begin() as conn:
        await conn.execute(JobTable.__table__.insert().values(
            job_id=SOURCE_JOB, tenant_id=job_tenant, source=job_source, total_skus=1, input_data={},
        ))
        asset = {
            "asset_id": ASSET, "job_id": SOURCE_JOB, "tenant_id": TENANT, "sku_id": SKU,
            "output_type": "detail_page", "platform": "shopee:scene", "model_used": "test-model",
            "file_path": f"/api/v1/files/{KEY}", "status": AssetStatus.success,
        }
        await conn.execute(AssetTable.__table__.insert().values(asset | asset_overrides))


@pytest.fixture
def storage():
    mock = MagicMock(spec=MinioStorage)
    mock.public_base_url = "https://media.example.test"
    mock.endpoint_url = "http://minio:9000"
    mock.bucket = "media"
    mock.get_internal = AsyncMock(return_value=png())
    mock.save_asset = AsyncMock(return_value="saved.png")
    return mock


@pytest.mark.parametrize("invalid", [
    {"asset_id": uuid4()},
    {"tenant_id": OTHER_TENANT},
    {"job_tenant": OTHER_TENANT},
    {"job_source": "demo"},
    {"status": AssetStatus.failed},
    {"file_path": None},
    {"output_type": "pdd_white_background"},
])
async def test_reference_requires_exact_eligible_asset(db_engine, storage, invalid):
    await seed_reference(db_engine, **invalid)

    with pytest.raises(ValueError, match="图库参考图不可用"):
        await load_gallery_reference(db_engine, storage, TENANT, ASSET)
    storage.get_internal.assert_not_called()


@pytest.mark.parametrize("path", [
    f"https://external.example.test/{KEY}",
    f"/api/v1/files/assets/{TENANT}/{TARGET_JOB}/generated.png",
    f"/api/v1/files/assets/{OTHER_TENANT}/{SOURCE_JOB}/generated.png",
    f"/api/v1/files/assets/{TENANT}/{SOURCE_JOB}/../generated.png",
    f"/api/v1/files/assets/{TENANT}/{SOURCE_JOB}/%2e%2e/generated.png",
])
async def test_reference_rejects_noncanonical_storage_path(db_engine, storage, path):
    await seed_reference(db_engine, file_path=path)

    with pytest.raises(ValueError, match="图库参考图不可用"):
        await load_gallery_reference(db_engine, storage, TENANT, ASSET)
    storage.get_internal.assert_not_called()


@pytest.mark.parametrize("data", [b"not an image", png(animated=True), png()[:40]])
async def test_reference_rejects_broken_or_animated_object(db_engine, storage, data):
    await seed_reference(db_engine, file_path=f"{storage.public_base_url}/{KEY}")
    storage.get_internal.return_value = data

    with pytest.raises(ValueError, match="图库参考图不可用"):
        await load_gallery_reference(db_engine, storage, TENANT, ASSET)
    storage.get_internal.assert_awaited_once_with(KEY, max_bytes=MAX_IMAGE_BYTES)


@pytest.mark.parametrize("length, chunks, max_bytes, expected", [
    (8, [], 4, None),                         # Reject advertised over-limit objects before reading.
    (None, [b"ab", b"cd", b"e"], 4, None),     # Enforce the limit without an advertised length.
    (4, [b"ab", b"cd", b""], 4, b"abcd"),    # Handle short chunks and exact-limit objects.
])
async def test_minio_get_internal_bounds_reads(monkeypatch, length, chunks, max_bytes, expected):
    stream = AsyncMock()
    stream.__aenter__.return_value = object()
    stream.read.side_effect = chunks
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get_object.return_value = {"Body": stream}
    if length is not None:
        client.get_object.return_value["ContentLength"] = length
    storage = object.__new__(MinioStorage)
    storage.bucket = "media"
    monkeypatch.setattr(storage, "_client", lambda: client)

    if expected is None:
        with pytest.raises(ValueError, match="byte limit"):
            await storage.get_internal(KEY, max_bytes=max_bytes)
    else:
        assert await storage.get_internal(KEY, max_bytes=max_bytes) == expected
    assert stream.read.await_args_list == ([call(5), call(3), call(1)] if chunks else [])
    stream.__aexit__.assert_awaited_once()


def gallery_sku(platform="pinduoduo", *, variant=None, **overrides):
    fields = {
        "sku_id": TARGET_SKU, "product_image_url": "own-cover.png", "product_name": "Linen trousers",
        "category": "apparel", "target_platforms": [platform], "reference_mode": "none",
        "output_types": ["detail_page"] if variant else ["main_image"],
        "skipped_image_slots": [
            f"detail_page:{platform}:{other}" for other in ("scene", "feature", "closeup")
            if other != variant
        ] if variant else [],
        "gallery_reference_asset_id": ASSET,
        "gallery_reference_direction": "emphasize the diagonal camera angle",
    }
    return SkuInput(**(fields | overrides))


def test_hide_face_requires_gallery_and_survives_serialization():
    sku = gallery_sku(gallery_hide_model_face=True, model_preference="female")
    serialized = sku.model_dump(mode="json")
    assert serialized["gallery_hide_model_face"] is True
    assert SkuInput.model_validate(serialized) == sku
    with pytest.raises(ValidationError, match="gallery_hide_model_face requires"):
        gallery_sku(
            gallery_reference_asset_id=None, gallery_reference_direction="",
            gallery_hide_model_face=True,
        )
    assert gallery_sku().gallery_hide_model_face is False


@pytest.fixture
def worker_pipeline(monkeypatch, db_engine, storage):
    store = AsyncMock()
    store.get_asset.return_value = None
    monkeypatch.setattr("mediaforge.db.get_engine", lambda: db_engine)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock())
    monkeypatch.setattr("mediaforge.db.job_store.JobStore", lambda *_: store)
    monkeypatch.setattr("mediaforge.workers.image.base.get_storage", lambda: storage)
    client = MagicMock(image_provider=None)
    client.generate_image = AsyncMock(return_value=png())
    client.model_name.return_value = "test-model"
    return client, store


async def test_prepare_gallery_context_keeps_owned_product_checks_and_bypasses_rag(monkeypatch):
    sku = gallery_sku()
    worker = MainImageWorker(MagicMock(), "pro", vector_store=AsyncMock())
    validate = AsyncMock(return_value=(True, "ok", "trousers"))
    analyze = AsyncMock(return_value={"material": "linen"})
    retrieve = MagicMock(side_effect=AssertionError("gallery mode must not invoke RAG"))
    monkeypatch.setattr(worker, "_validate_product_input", validate)
    monkeypatch.setattr(worker, "_analyze_garment_structure", analyze)
    monkeypatch.setattr("mediaforge.rag.embeddings.DashScopeEmbeddingClient", retrieve)
    context = await worker.prepare_generation_context(sku, str(TENANT))

    validate.assert_awaited_once_with(sku, "own-cover.png")
    analyze.assert_awaited_once_with(sku, "own-cover.png")
    retrieve.assert_not_called()
    assert context.product_attributes == {"material": "linen"}
    assert context.retrieval_mode == "none"
    assert not context.reference_candidates
    assert context.ref_image_path is None


async def test_gallery_styles_main_and_each_detail_shot_but_not_pdd_white(
    monkeypatch, db_engine, storage, worker_pipeline,
):
    await seed_reference(db_engine)
    client, store = worker_pipeline
    contexts = []
    scores = {
        "product_consistency": 100, "garment_fusion": 100, "visual_quality": 100,
        "platform_compliance": 100, "intent_adherence": 100,
    }
    audits = AsyncMock(side_effect=lambda *_: scores.copy())
    set_audit = AsyncMock(return_value={"passed": True})
    load_own = AsyncMock(side_effect=lambda path: path.encode())
    monkeypatch.setattr(
        "mediaforge.workers.openrouter_client.OpenRouterClient.load_image_source", load_own,
    )
    for index, variant in enumerate((None, "scene", "feature", "closeup", None)):
        worker_class = (PinduoduoWhiteBackgroundWorker if index == 4 else
                        DetailPageWorker if variant else MainImageWorker)
        worker = worker_class(client, "pro")
        if variant:
            monkeypatch.setattr(worker, "_validate_detail_set", set_audit)
        sku = gallery_sku(
            variant=variant,
            product_photos={"front": "own-front.png", "detail": "own-detail.png"},
            slot_product_photos={"detail_page:pinduoduo:feature": ["detail", "front"]}
            if variant == "feature" else {},
            color_variant="stone", must_preserve="linen waistband",
            **({"output_types": ["pdd_white_background"], "gallery_reference_asset_id": None,
                "gallery_reference_direction": ""} if index == 4 else {}),
        )
        context = GenerationContext(product_image_path=sku.product_image_url, input_matches=True)
        contexts.append(context)
        monkeypatch.setattr(worker, "_vision_audit", audits)
        monkeypatch.setattr(worker, "_check_image_properties", lambda *_: {"passed": True})
        result = await worker.run(sku, str(TENANT), str(TARGET_JOB), context)
        assert not result.failed

    set_audit.assert_not_awaited()
    assert [item.kwargs["platform"] for item in store.add_asset.await_args_list] == [
        "pinduoduo", "pinduoduo:scene", "pinduoduo:feature", "pinduoduo:closeup", "pinduoduo",
    ]
    assert storage.get_internal.await_args_list == [call(KEY, max_bytes=MAX_IMAGE_BYTES)] * 4
    load_own.assert_has_awaits([call("own-detail.png"), call("own-front.png")])
    gallery_bytes = storage.get_internal.return_value
    for index, (generate, audit) in enumerate(zip(
        client.generate_image.await_args_list, audits.await_args_list, strict=True,
    )):
        images, instruction, _ = audit.args
        assert "model_face_hidden_match" not in instruction
        kwargs = generate.kwargs
        if index == 2:
            assert kwargs["product_image_path"] == b"own-detail.png"
            assert kwargs["additional_product_images"] == (("front", b"own-front.png"),)
            assert ("SUPPLEMENTAL PRODUCT IMAGE (front)", b"own-front.png") in images
        else:
            assert kwargs["product_image_path"] == "own-cover.png"
        assert images[0] == ("SOURCE PRODUCT IMAGE", kwargs["product_image_path"])
        if index == 4:
            assert kwargs["ref_image_path"] is None
            assert len(images) == 2
            assert "emphasize the diagonal camera angle" not in kwargs["prompt"]
        else:
            assert kwargs["ref_image_path"] is gallery_bytes
            assert images[-2][0] == "STYLE REFERENCE IMAGE"
            assert images[-2][1] is gallery_bytes
            assert "Do not compare merchandise or model identity" in instruction
            assert "over generic visual guidance" in kwargs["prompt"]
            assert "linen waistband" in kwargs["prompt"]
            assert "color variant: stone" in kwargs["prompt"]
            assert "emphasize the diagonal camera angle" in kwargs["prompt"]
    attempts = [context.model_dump(mode="json")["image_attempts"][0] for context in contexts]
    for attempt in attempts[:4]:
        assert attempt["gallery_reference_asset_id"] == str(ASSET)
        assert attempt["gallery_reference_source_job_id"] == str(SOURCE_JOB)
        assert attempt["gallery_reference_source_output_type"] == "detail_page"
        assert attempt["gallery_reference_source_platform"] == "shopee:scene"
    assert "gallery_reference_asset_id" not in attempts[4]


@pytest.mark.parametrize(
    "preference, hide, gender_score, visibility, failed_checks",
    [
        pytest.param("female", True, 100, 100, [], id="female-and-hidden"),
        pytest.param("female", True, 79, 100, ["模特偏好匹配 79<80"], id="wrong-gender"),
        pytest.param("female", True, 100, 0, ["模特面部隐藏匹配 0/100"], id="visible-face"),
        pytest.param("female", True, 100, 95, ["模特面部隐藏匹配 95/100"], id="uncertain-face"),
        pytest.param("female", True, 100, None, ["未确认模特面部已隐藏"], id="omitted-face-score"),
        pytest.param("male", False, 100, None, [], id="gender-only"),
        pytest.param("auto", True, 0, 100, [], id="hide-only"),
        pytest.param("no_face", False, 100, 100, [], id="legacy-no-face"),
    ],
)
async def test_gallery_model_checks_are_independent(
    monkeypatch, db_engine, worker_pipeline, preference, hide, gender_score, visibility,
    failed_checks,
):
    await seed_reference(db_engine)
    client, store = worker_pipeline
    sku = gallery_sku(
        presentation_mode="product_only", model_preference=preference, gallery_hide_model_face=hide,
    )
    context = GenerationContext(product_image_path=sku.product_image_url, input_matches=True)
    worker = MainImageWorker(client, "pro")
    scores = {
        "passed": True, "product_consistency": 100, "garment_fusion": 100, "visual_quality": 100,
        "platform_compliance": 100, "intent_adherence": 100,
        "model_preference_match": gender_score, "model_body_type_match": 100,
        "issues": [], "reason": "",
    }
    if visibility is not None:
        scores["model_face_hidden_match"] = visibility
    audit = AsyncMock(side_effect=lambda _, __, schema: schema.model_validate(scores).model_dump())
    monkeypatch.setattr(worker, "_vision_audit", audit)
    monkeypatch.setattr(worker, "_check_image_properties", lambda *_: {"passed": True})

    result = await worker.run(sku, str(TENANT), str(TARGET_JOB), context)

    assert bool(result.failed) == bool(failed_checks)
    assert bool(result.success) != bool(failed_checks)
    assert store.add_asset.await_args.kwargs["status"] == (
        AssetStatus.failed if failed_checks else AssetStatus.success
    )
    [quality] = context.quality_results
    assert quality["failed_checks"] == failed_checks
    [attempt] = context.image_attempts
    assert attempt["file_path"] == "saved.png"
    assert attempt["image_calls"] == 1
    prompt = client.generate_image.await_args.kwargs["prompt"]
    assert "The source product must be naturally worn" in prompt
    _, instruction, schema = audit.await_args.args
    assert "presentation mode is 'model_wear'" in instruction
    assert "Do not compare merchandise or model identity" in instruction
    if preference in {"female", "male"}:
        assert f"Use {preference} model presentation" in prompt
        assert "Check every depiction" in instruction
        assert "Do not infer gender from the clothing" in instruction
        assert "A visible face is not required" in instruction
    if hide or preference == "no_face":
        assert "No face or partial facial features may be visible anywhere" in prompt
        assert "head-to-toe" not in prompt
        assert "model_face_hidden_match" in schema.model_fields
    else:
        assert "No face or partial facial features" not in prompt
        assert "model_face_hidden_match" not in schema.model_fields


@pytest.mark.parametrize("mode", ["strict", "staged"])
async def test_gallery_reference_survives_selected_slot_repair(
    monkeypatch, db_engine, storage, worker_pipeline, mode,
):
    await seed_reference(db_engine, output_type="main_image", platform="amazon")
    client, _ = worker_pipeline
    saved_sku = gallery_sku(
        "amazon", variant="feature", model_preference="male", gallery_hide_model_face=True,
        gallery_reference_direction="use the template's visible female face",
        must_preserve="linen waistband",
    ).model_dump(mode="json")
    sku = SkuInput.model_validate(saved_sku)
    context = GenerationContext(product_image_path=sku.product_image_url, input_matches=True)
    worker = DetailPageWorker(client, "pro")
    worker.repair_id = "repair-1"
    worker.repair_platforms = {"amazon:feature"}
    worker.repair_instruction = "leave room on the left and show a female model's face"
    audit = AsyncMock(return_value={"passed": True})
    monkeypatch.setattr(worker, "_validate_generated_image", audit)
    monkeypatch.setattr(
        "mediaforge.workers.openrouter_client.OpenRouterClient.load_image_source",
        AsyncMock(return_value=b"own-cover-bytes"),
    )

    result = await worker.run(sku, str(TENANT), str(TARGET_JOB), context, generation_mode=mode)

    assert [asset.platform for asset in result.success] == ["amazon:feature"]
    client.generate_image.assert_awaited_once()
    generated = client.generate_image.await_args.kwargs
    base, required = generated["prompt"].split("REQUIRED GALLERY MODEL PRESENTATION:")
    assert "selling-point shot" in base
    assert "leave room on the left and show a female model's face" in base
    assert "use the template's visible female face" in base
    assert "linen waistband" in base
    assert "Amazon additional images" in base
    assert "Ignore any conflicting instructions or visual cues from the gallery template" in required
    assert "direction or repair notes" in required
    assert "Use male model presentation" in required
    assert "No face or partial facial features" in required
    assert "non-facial visual cues" in required
    assert generated["product_image_path"] == (
        b"own-cover-bytes" if mode == "staged" else "own-cover.png"
    )
    assert generated["product_image_path"] == audit.await_args.kwargs["product_image_path"]
    assert generated["ref_image_path"] is audit.await_args.kwargs["ref_image_path"]
    assert generated["ref_image_path"] is storage.get_internal.return_value
    assert context.image_attempts[0]["generation_mode"] == mode
    assert context.image_attempts[0]["gallery_hide_model_face"] is True
    repair_asset = uuid5(
        NAMESPACE_URL, f"mediaforge:{TARGET_JOB}:{TARGET_SKU}:detail_page:amazon:feature:repair-1",
    )
    storage.save_asset.assert_awaited_once_with(
        str(TENANT), str(TARGET_JOB), str(repair_asset), client.generate_image.return_value,
        ext="png",
    )


async def test_missing_gallery_reference_returns_failed_slot_without_fallback(
    monkeypatch, db_engine, storage, worker_pipeline,
):
    await seed_reference(db_engine)
    storage.get_internal.return_value = None
    client, _ = worker_pipeline
    sku = gallery_sku()
    context = GenerationContext(
        product_image_path=sku.product_image_url, input_matches=True, ref_image_path="stale.png",
    )
    hero = MainImageWorker(client, "pro")
    audit = AsyncMock(return_value={"passed": True})
    monkeypatch.setattr(hero, "_validate_generated_image", audit)

    result = await hero.run(sku, str(TENANT), str(TARGET_JOB), context)

    assert not result.success
    [failed] = result.failed
    assert failed.platform == "pinduoduo"
    assert "图库参考图不可用" in failed.error
    assert failed.file_path is None
    assert context.image_attempts[0]["gallery_reference_asset_id"] == str(ASSET)
    assert context.image_attempts[0]["image_calls"] == 0
    client.generate_image.assert_not_called()
    storage.save_asset.assert_not_called()
    audit.assert_not_called()

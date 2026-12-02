import io
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from PIL import Image
from pydantic import ValidationError

from mediaforge.gateway.routers.tasks import _exception_code
from mediaforge.models.job import (
    AssetOutput,
    BatchSubmitPayload,
    GenerationContext,
    SkuInput,
    generation_slots,
)
from mediaforge.observability.cost_tracker import image_cost_estimate
from mediaforge.orchestrator.nodes import route_after_generation
from mediaforge.workers.image.detail_page import DetailPageWorker
from mediaforge.workers.image.main_image import MainImageWorker
from mediaforge.workers.image.pinduoduo_white_background import (
    PinduoduoWhiteBackgroundWorker,
)
from mediaforge.workers.platform_rules import aspect_ratio_for, generation_instruction


def _apparel_photo_input(**changes):
    return {
        "sku_id": "ordered-photos",
        "product_image_url": "cover.jpg",
        "product_name": "Jacket",
        "category": "apparel",
        "target_platforms": ["amazon"],
        "output_types": ["main_image", "detail_page"],
        "product_photos": {"front": "front.jpg", "back": "back.jpg", "detail": "detail.jpg"},
        "color_variant": "Navy",
        **changes,
    }


def test_sku_accepts_legacy_roles_and_validates_ordered_selections():
    main = "main_image:amazon"
    scene = "detail_page:amazon:scene"
    sku = SkuInput.model_validate(_apparel_photo_input(slot_product_photos={
        main: "front",
        scene: ["back", "detail", "front"],
    }))
    assert sku.product_photo_roles(main) == ["front"]
    assert SkuInput.model_validate_json(sku.model_dump_json()).product_photo_roles(scene) == [
        "back", "detail", "front",
    ]
    for changes in (
        {"slot_product_photos": {main: []}},
        {"slot_product_photos": {main: ["back", "back"]}},
        {"slot_product_photos": {main: ["back", "detail"]}, "product_photos": {"back": "back.jpg"}},
        {"skipped_image_slots": ["main_image:shopee"]},
        {"output_types": ["main_image"], "skipped_image_slots": [main]},
    ):
        with pytest.raises(ValidationError):
            SkuInput.model_validate(_apparel_photo_input(**changes))


@pytest.mark.asyncio
async def test_worker_passes_ordered_product_photos_to_generation_and_audit_and_omits_skips(monkeypatch):
    store = AsyncMock()
    store.get_asset.return_value = None
    monkeypatch.setattr("mediaforge.db.job_store.JobStore", lambda *_: store)
    monkeypatch.setattr("mediaforge.db.get_engine", lambda: None)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock())
    storage = AsyncMock()
    storage.save_asset.side_effect = ["feature.png", "closeup.png"]
    monkeypatch.setattr("mediaforge.workers.image.base.get_storage", lambda: storage)
    client = AsyncMock()
    client.generate_image.return_value = b"generated"
    client.model_name = MagicMock(return_value="test-model")
    worker = DetailPageWorker(client=client, model="pro")
    audit = AsyncMock(return_value={"passed": True})
    monkeypatch.setattr(worker, "_validate_generated_image", audit)
    sku = SkuInput.model_validate(_apparel_photo_input(
        product_photos={role: f"/api/v1/files/{role}.png" for role in ("front", "back", "detail")},
        slot_product_photos={
            "detail_page:amazon:scene": "back",
            "detail_page:amazon:feature": ["back", "detail", "front"],
        },
        skipped_image_slots=["detail_page:amazon:scene"],
    ))
    context = GenerationContext(product_image_path="cover.jpg", input_matches=True, ref_image_path="style.jpg")
    photos = {}
    for role, color in (("front", "red"), ("back", "blue"), ("detail", "green")):
        image = io.BytesIO()
        Image.new("RGB", (24, 24), color).save(image, format="PNG")
        photos[f"{role}.png"] = image.getvalue()
    monkeypatch.setattr("mediaforge.storage.get_storage", lambda: storage)
    storage.get_internal.side_effect = photos.get

    result = await worker.run(sku, "tenant", "job", context)

    assert not result.failed
    assert [asset.platform for asset in result.success] == ["amazon:feature", "amazon:closeup"]
    assert generation_slots(sku.target_platforms, sku.output_types, sku.skipped_image_slots) == [
        ("main_image", "amazon"), ("detail_page", "amazon:feature"), ("detail_page", "amazon:closeup"),
    ]
    quote = image_cost_estimate(BatchSubmitPayload(skus=[sku]), "test-model")
    assert (quote["slots"], quote["maximum_image_calls"]) == (3, 9)
    for request in (client.generate_image.await_args_list[0], audit.await_args_list[0]):
        assert request.kwargs["product_image_path"] == photos["back.png"]
        assert request.kwargs["additional_product_images"] == (("detail", photos["detail.png"]), ("front", photos["front.png"]))
        assert request.kwargs["ref_image_path"] == "style.jpg"
    assert "Preserve the selected color variant: Navy" in client.generate_image.await_args_list[0].kwargs["prompt"]
    assert context.image_attempts[0]["product_input_photos"] == [
        {"role": "back", "url": "/api/v1/files/back.png"}, {"role": "detail", "url": "/api/v1/files/detail.png"},
        {"role": "front", "url": "/api/v1/files/front.png"},
    ]
    assert context.image_attempts[1]["product_input_photos"] == [{"role": "cover", "url": "cover.jpg"}]
    assert [request.args for request in storage.get_internal.await_args_list] == [("back.png",), ("detail.png",), ("front.png",)]


@pytest.mark.parametrize(("mode", "missing_role", "unavailable_bytes", "label"), [
    ("standard", "back", None, "背面"),
    ("staged", "detail", b"corrupt photo", "细节"),
    ("staged", "cover", None, "封面"),
])
@pytest.mark.asyncio
async def test_unavailable_photo_fails_only_its_slot_before_image_calls(monkeypatch, mode, missing_role, unavailable_bytes, label):
    store = AsyncMock()
    store.get_asset.return_value = None
    monkeypatch.setattr("mediaforge.db.job_store.JobStore", lambda *_: store)
    monkeypatch.setattr("mediaforge.db.get_engine", lambda: None)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock())
    storage = AsyncMock()
    storage.save_asset.return_value = "saved.png"
    monkeypatch.setattr("mediaforge.workers.image.base.get_storage", lambda: storage)
    monkeypatch.setattr("mediaforge.storage.get_storage", lambda: storage)
    buffer = io.BytesIO()
    Image.new("RGB", (24, 24), "blue").save(buffer, format="PNG")
    image = buffer.getvalue()
    photos = {f"{role}.png": image for role in ("cover", "front", "back", "detail")}
    photos[f"{missing_role}.png"] = unavailable_bytes
    storage.get_internal.side_effect = photos.get
    client = AsyncMock()
    client.generate_image.return_value = b"generated"
    client.model_name = MagicMock(return_value="test-model")
    worker = DetailPageWorker(client=client, model="pro")
    audit = AsyncMock(return_value={"passed": True})
    monkeypatch.setattr(worker, "_validate_generated_image", audit)
    sku = SkuInput.model_validate(_apparel_photo_input(
        product_image_url="/api/v1/files/cover.png",
        product_photos={role: f"/api/v1/files/{role}.png" for role in ("front", "back", "detail")},
        slot_product_photos={
            "detail_page:amazon:closeup": ["front"],
            **({"detail_page:amazon:feature": ["back", "detail"]} if missing_role != "cover" else {}),
        },
        skipped_image_slots=["detail_page:amazon:scene"],
    ))
    context = GenerationContext(product_image_path=sku.product_image_url, input_matches=True)

    result = await worker.run(sku, "tenant", "job", context, generation_mode=mode)

    assert [asset.platform for asset in result.failed] == ["amazon:feature"]
    assert f"{label}照片无法读取" in result.failed[0].error
    assert _exception_code(result.failed[0].error) == "original_missing"
    assert route_after_generation({"failed": result.failed}) == "finalize_job"
    assert [asset.platform for asset in result.success] == ["amazon:closeup"]
    expected_calls = 2 if mode == "staged" else 1
    assert client.generate_image.await_count == expected_calls
    assert [attempt["image_calls"] for attempt in context.image_attempts] == [0, expected_calls]
    assert client.generate_image.await_args.kwargs["product_image_path"] == image
    assert audit.await_count == storage.save_asset.await_count == 1

    # Repair reads the source again and reuses the already successful slot.
    photos[f"{missing_role}.png"] = image
    store.get_asset.side_effect = [None, dict(status="success", model_used="test-model", file_path="saved.png")]
    repaired = await worker.run(sku, "tenant", "job", context, generation_mode=mode)
    assert not repaired.failed
    assert [asset.platform for asset in repaired.success] == ["amazon:feature", "amazon:closeup"]
    assert client.generate_image.await_count == expected_calls * 2
    assert storage.get_internal.await_args_list.count(call(f"{missing_role}.png")) == 2


@pytest.mark.asyncio
async def test_main_image_worker_generates_per_platform(monkeypatch):
    mock_client = AsyncMock()
    mock_client.generate_image.return_value = b"\x89PNG"
    mock_client.model_name = MagicMock(return_value="google/gemini-3-pro-image")
    mock_storage = MagicMock()
    mock_storage.save_asset = AsyncMock(
        return_value="http://localhost:9000/mediaforge/assets/t-1/j-1/a.png"
    )
    monkeypatch.setattr(
        "mediaforge.workers.image.base.get_storage", lambda: mock_storage
    )

    worker = MainImageWorker(
        client=mock_client,
        model="pro",
    )
    sku = SkuInput(
        sku_id="SKU-001",
        product_image_url="https://example.com/img.jpg",
        product_name="Silk Dress",
        category="apparel",
        target_platforms=["amazon", "shopee"],
        output_types=["main_image"],
        market="US",
    )
    async def generate_for_platform(**kwargs):
        return AssetOutput(
            sku_id=kwargs["sku"].sku_id,
            output_type="main_image",
            model_used="google/gemini-3-pro-image",
            platform=kwargs["platform"],
            status="success",
            file_path=f"https://example.com/{kwargs['platform']}.png",
        )

    monkeypatch.setattr(worker, "_generate_and_save", generate_for_platform)
    context = GenerationContext(
        product_image_path=sku.product_image_url,
        input_matches=True,
        retrieval_mode="none",
    )
    result = await worker.run(
        sku, tenant_id="t-1", job_id="j-1", generation_context=context
    )
    assert len(result.success) == 2
    assert result.success[0].platform == "amazon"
    assert result.success[1].platform == "shopee"


@pytest.mark.asyncio
async def test_pinduoduo_white_background_worker_generates_one_dedicated_asset(monkeypatch):
    worker = PinduoduoWhiteBackgroundWorker(client=AsyncMock(), model="fast")
    sku = SkuInput(
        sku_id="SKU-PDD",
        product_image_url="https://example.com/product.png",
        product_name="Cotton Shirt",
        category="apparel",
        target_platforms=["pinduoduo", "shein"],
        output_types=["main_image", "pdd_white_background"],
        presentation_mode="model_wear",
        style_hint="outdoor lifestyle scene",
    )
    captured = {}

    async def generate(**kwargs):
        captured.update(kwargs)
        return AssetOutput(
            sku_id=sku.sku_id,
            output_type="pdd_white_background",
            model_used="openai/gpt-image-2",
            platform="pinduoduo",
            status="success",
            file_path="https://example.com/pdd-white.png",
        )

    monkeypatch.setattr(worker, "_generate_and_save", generate)
    context = GenerationContext(
        product_image_path=sku.product_image_url,
        input_matches=True,
        retrieval_mode="none",
        presentation_mode="model_wear",
    )
    result = await worker.run(sku, "tenant", "job", generation_context=context)

    assert len(result.success) == 1
    assert captured["platform"] == "pinduoduo"
    assert captured["aspect_ratio"] == "1:1"
    assert captured["ref_image_path"] is None
    assert "outdoor lifestyle scene" not in captured["prompt"]
    assert worker._resolve_presentation_mode(sku) == "product_only"


def test_pinduoduo_white_background_export_is_480_square_under_3mb():
    source = io.BytesIO()
    Image.new("RGB", (1536, 1536), (255, 255, 255)).save(source, format="PNG")
    worker = PinduoduoWhiteBackgroundWorker(client=MagicMock(), model="fast")

    exported = worker._prepare_storage_image(source.getvalue())
    checks = worker._storage_image_checks(exported)

    assert checks["passed"] is True
    assert checks["width"] == 480
    assert checks["height"] == 480
    assert checks["bytes"] < 3 * 1024 * 1024


def test_shein_and_temu_platform_rules_are_selected():
    assert aspect_ratio_for("shein", "main_image") == "1:1"
    assert aspect_ratio_for("shein", "detail_page") == "3:4"
    assert aspect_ratio_for("temu", "main_image") == "1:1"
    assert aspect_ratio_for("temu", "detail_page") == "1:1"
    assert "SHEIN" in generation_instruction("shein", "main_image")
    assert "Temu" in generation_instruction("temu", "detail_page")


def test_model_body_type_defaults_and_plus_size_prompt_are_independent():
    defaults = SkuInput.model_validate(_apparel_photo_input())
    assert defaults.model_body_type == "auto"
    assert GenerationContext().model_body_type == "auto"

    sku = SkuInput.model_validate(
        _apparel_photo_input(model_body_type="plus_size", model_preference="female")
    )
    prompt = MainImageWorker(client=MagicMock(), model="pro")._build_prompt(
        sku, platform="amazon"
    )

    assert "plus-size model" in prompt
    assert "female model" in prompt
    assert "model_preference" not in prompt
    assert "waist, crotch, leg width" in prompt
    assert "do not stretch, narrow, widen or otherwise distort the garment" in prompt

    non_apparel = SkuInput.model_validate(
        _apparel_photo_input(
            product_name="ceramic mug",
            category="kitchenware",
            output_types=["main_image"],
            model_body_type="plus_size",
        )
    )
    assert MainImageWorker._resolve_presentation_mode(non_apparel) == "model_wear"


@pytest.mark.asyncio
async def test_plus_size_model_audit_blocks_mismatch_and_auto_keeps_legacy_pass(monkeypatch):
    image = io.BytesIO()
    Image.new("RGB", (2048, 2048), "white").save(image, format="PNG")
    worker = MainImageWorker(client=MagicMock(), model="pro")
    sku = SkuInput.model_validate(
        _apparel_photo_input(
            model_body_type="plus_size",
            model_preference="female",
            presentation_mode="model_wear",
        )
    )
    audit_payload = {
        "passed": True,
        "product_consistency": 95,
        "garment_fusion": 95,
        "visual_quality": 90,
        "platform_compliance": 90,
        "model_preference_match": 100,
        "model_body_type_match": 65,
        "intent_adherence": 90,
        "issues": [],
        "reason": "人物看起来不是大码体型",
    }
    vision = AsyncMock(return_value=audit_payload)
    monkeypatch.setattr(worker, "_vision_audit", vision)

    result = await worker._validate_generated_image(
        sku=sku,
        platform="amazon",
        aspect_ratio="1:1",
        image_size="2K",
        product_image_path=image.getvalue(),
        ref_image_path=None,
        generated_image=image.getvalue(),
    )

    assert result["passed"] is False
    assert result["failed_checks"] == ["模特体型匹配 65<80"]
    assert "plus_size" in vision.await_args.args[1]
    assert "female" in vision.await_args.args[1]
    assert "natural drape" in vision.await_args.args[1]
    assert "waist, crotch" in vision.await_args.args[1]
    assert "leg width" in vision.await_args.args[1]

    defaults = SkuInput.model_validate(
        _apparel_photo_input(model_body_type="auto", presentation_mode="model_wear")
    )
    assert defaults.model_body_type == "auto"

    auto_audit = {**audit_payload, "model_body_type_match": 0}
    vision.return_value = auto_audit
    legacy_sku = SkuInput.model_validate(
        _apparel_photo_input(model_body_type="auto", presentation_mode="model_wear")
    )
    legacy_result = await worker._validate_generated_image(
        sku=legacy_sku,
        platform="amazon",
        aspect_ratio="1:1",
        image_size="2K",
        product_image_path=image.getvalue(),
        ref_image_path=None,
        generated_image=image.getvalue(),
    )
    assert legacy_result["passed"] is True
    assert "模特体型匹配" not in "；".join(legacy_result["failed_checks"])

    product_only = SkuInput.model_validate(
        _apparel_photo_input(
            model_body_type="plus_size",
            presentation_mode="product_only",
            output_types=["main_image"],
        )
    )
    vision.return_value = {**auto_audit, "model_body_type_match": 0}
    product_only_result = await worker._validate_generated_image(
        sku=product_only,
        platform="amazon",
        aspect_ratio="1:1",
        image_size="2K",
        product_image_path=image.getvalue(),
        ref_image_path=None,
        generated_image=image.getvalue(),
    )
    assert product_only_result["passed"] is True
    assert not any("体型" in check for check in product_only_result["failed_checks"])

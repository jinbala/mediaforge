from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError
from PIL import Image
from pydantic import SecretStr

from mediaforge.orchestrator import style_unify as worker
from mediaforge.workers.openrouter_client import OpenRouterClient


def photo(color, format="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (6, 8), color).save(buffer, format)
    return buffer.getvalue()


class Storage:
    bucket = "test"

    def __init__(self, objects):
        self.objects = objects
        self.reads = []
        self.writes = []

    @asynccontextmanager
    async def _client(self):
        yield self

    async def get_object(self, *, Bucket, Key):
        assert Bucket == self.bucket
        self.reads.append(Key)
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        data = self.objects[Key]
        return {"ContentLength": len(data), "Body": Body(data)}

    async def put_object(self, *, Bucket, Key, Body, ContentType, IfNoneMatch):
        assert Bucket == self.bucket
        assert IfNoneMatch == "*"
        assert ContentType == "image/png"
        if Key in self.objects:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.writes.append(Key)
        self.objects[Key] = Body


class Body:
    def __init__(self, data):
        self.data = data

    async def __aenter__(self):
        return object()

    async def __aexit__(self, *_):
        pass

    async def iter_chunks(self, chunk_size):
        for offset in range(0, len(self.data), chunk_size):
            yield self.data[offset : offset + chunk_size]


POSITIVE = {
    "details_match": True,
    "round_drawstring_verified": True,
    "original_scene_preserved": True,
    "issues": [],
}


@pytest.fixture
def setup(monkeypatch):
    tenant, job, asset = uuid4(), uuid4(), str(uuid4())
    source_key = f"assets/{tenant}/{uuid4()}/{asset}.png"
    reference_key = f"uploads/{tenant}/{uuid4()}.png"
    target, standard = photo("navy"), photo("yellow")
    storage = Storage({source_key: target, reference_key: standard})
    snapshot = {
        "sku_id": "540",
        "reference_key": reference_key,
        "requirements": "抽绳应为圆形，不能改成扁形",
        "trial_asset_id": asset,
        "items": [
            {"asset_id": str(uuid4()), "source_key": f"assets/{tenant}/not-picked.png"},
            {"asset_id": asset, "source_key": source_key},
        ],
    }
    generator = SimpleNamespace(
        api_key="test-only", generate_image=AsyncMock(return_value=photo("navy", "JPEG")),
    )

    async def audit(**kwargs):
        assert storage.writes
        return POSITIVE

    auditor = SimpleNamespace(
        api_key="test-audit-only",
        _encode_image=AsyncMock(side_effect=["target", "standard", "result"]),
        structured_chat_completion=AsyncMock(side_effect=audit),
    )

    def client(**kwargs):
        return generator if "image_provider" in kwargs else auditor

    provider = AsyncMock(return_value=None)
    client_factory = Mock(side_effect=client)
    monkeypatch.setattr(worker, "get_storage", lambda: storage)
    monkeypatch.setattr(worker, "get_image_provider", provider)
    monkeypatch.setattr(worker, "OpenRouterClient", client_factory)
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(
        default_image_model="pro", quality_model="test/vision"
    ))
    return SimpleNamespace(
        tenant=tenant, job=job, asset=asset, snapshot=snapshot, storage=storage,
        source_key=source_key, reference_key=reference_key, target=target, standard=standard,
        generator=generator, auditor=auditor, provider=provider, client_factory=client_factory,
        run=lambda attempt=1, **kwargs: worker.edit_item(
            tenant, job, asset, attempt, snapshot, **kwargs,
        ),
        result_key=f"assets/{tenant}/style-unify/{job}/{asset}-1.png",
    )


async def test_trial_edits_only_target_and_audits_the_three_image_roles(setup, monkeypatch):
    setup.provider.return_value = SimpleNamespace(
        base_url="https://image.example.test/v1", api_format="openai",
        model_alias="fast", model_id="test/tenant-editor",
    )
    decrypt = Mock(return_value=SecretStr("mock-key"))
    monkeypatch.setattr(worker, "decrypt_api_key", decrypt)
    output = await setup.run()

    assert output == {
        "status": "ready", "result_key": setup.result_key,
        "checks": {"details_match": True, "original_scene_preserved": True, "issues": []},
    }
    assert setup.storage.reads == [setup.source_key, setup.reference_key]
    assert setup.storage.writes == [setup.result_key]
    result_bytes = setup.storage.objects[setup.result_key]
    with Image.open(BytesIO(result_bytes)) as image:
        assert image.format == "PNG"
    assert setup.storage.objects[setup.source_key] == setup.target
    assert setup.storage.objects[setup.reference_key] == setup.standard
    setup.provider.assert_awaited_once_with(setup.tenant)
    decrypt.assert_called_once_with(setup.provider.return_value)
    editing_connection = setup.client_factory.call_args_list[0].kwargs["image_provider"]
    assert editing_connection.model_id == "test/tenant-editor"
    assert setup.client_factory.call_args_list[1].kwargs == {}

    prompt, options = setup.generator.generate_image.call_args
    assert options["model"] == "fast" and options["aspect_ratio"] == "3:4"
    payload = await OpenRouterClient(api_key="test-only")._image_payload(*prompt, **options)
    combined_prompt = payload["prompt"]
    assert "authoritative SOURCE PRODUCT IMAGE" not in combined_prompt
    assert "Reference Image 1 is a supplemental STANDARD" in combined_prompt
    assert "Reference Image 2 is the STYLE REFERENCE IMAGE" in combined_prompt
    assert "Edit Reference Image 2 (TARGET)" in combined_prompt
    assert "sole source of evidence" in combined_prompt
    assert "original colorway" in combined_prompt
    assert "never a flat ribbon" in combined_prompt
    assert setup.snapshot["requirements"] in combined_prompt
    assert [ref["image_url"]["url"].split(",", 1)[1] for ref in payload["input_references"]] == [
        await OpenRouterClient._encode_image(image) for image in (setup.standard, setup.target)
    ]

    assert [call.args[0] for call in setup.auditor._encode_image.await_args_list] == [
        setup.target, setup.standard, result_bytes,
    ]
    request = setup.auditor.structured_chat_completion.call_args.kwargs
    assert request["model"] == "test/vision"
    system, evidence = request["messages"]
    assert "null when no mismatch is established" in system["content"]
    assert [block["text"] for block in evidence["content"][0:6:2]] == [
        "TARGET", "STANDARD", "RESULT",
    ]


async def test_refine_uses_last_result_but_audits_against_original(setup):
    last_result = photo("black")
    setup.storage.objects[setup.result_key] = last_result
    instruction = "圆抽绳稍短一点，其余不变"

    output = await setup.run(2, instruction=instruction, edit_base_key=setup.result_key)

    assert output["status"] == "ready"
    assert output["result_key"] != setup.result_key
    assert setup.storage.objects[setup.result_key] == last_result
    args, kwargs = setup.generator.generate_image.call_args
    assert "Refine Reference Image 3" in args[0] and instruction in args[0]
    assert kwargs["ref_image_path"] == last_result
    assert [data for _, data in kwargs["additional_product_images"]] == [
        setup.standard, setup.target,
    ]
    assert setup.auditor._encode_image.await_args_list[0].args[0] == setup.target
    request = setup.auditor.structured_chat_completion.call_args.kwargs
    assert instruction in request["messages"][1]["content"][-1]["text"]


@pytest.mark.parametrize(("verdict", "details", "scene"), [
    ({"round_drawstring_verified": False}, False, True),
    ({"round_drawstring_verified": None}, None, True),
    ({"details_match": False, "round_drawstring_verified": None}, False, True),
    ({"details_match": None}, None, True),
    ({"original_scene_preserved": False}, True, False),
    ({"original_scene_preserved": None}, True, None),
    ({"issues": ["背景不一致"]}, True, True),
])
async def test_nonpassing_audit_keeps_preview(setup, verdict, details, scene):
    setup.auditor.structured_chat_completion.side_effect = None
    setup.auditor.structured_chat_completion.return_value = {**POSITIVE, **verdict}
    output = await setup.run()

    assert output["status"] == "review_required"
    assert output["result_key"] in setup.storage.objects
    assert output["checks"]["details_match"] is details
    assert output["checks"]["original_scene_preserved"] is scene
    assert output["checks"]["issues"]


async def test_other_product_does_not_inherit_the_round_cord_requirement(setup):
    setup.snapshot.update(sku_id="another-sku", requirements="保持标准图的扁抽绳")
    setup.auditor.structured_chat_completion.return_value = {
        **POSITIVE, "round_drawstring_verified": None,
    }

    output = await setup.run()

    assert output["status"] == "ready"
    assert "circular cross-section" not in setup.generator.generate_image.call_args.args[0]
    assert "保持标准图的扁抽绳" in setup.generator.generate_image.call_args.args[0]


@pytest.mark.parametrize("problem", ["error", "timeout", "missing", "malformed", "missing_key"])
async def test_unavailable_or_invalid_audit_is_not_a_pass(setup, problem):
    audit = setup.auditor.structured_chat_completion
    if problem == "error":
        audit.side_effect = RuntimeError("provider failure with private data")
    elif problem == "timeout":
        audit.side_effect = TimeoutError
    elif problem == "missing":
        audit.side_effect = None
        audit.return_value = dict(POSITIVE)
        del audit.return_value["details_match"]
    elif problem == "malformed":
        audit.side_effect = None
        audit.return_value = {**POSITIVE, "details_match": "true"}
    else:
        setup.auditor.api_key = None

    output = await setup.run()
    assert output["status"] == "review_required"
    assert output["result_key"] in setup.storage.objects
    assert output["checks"] == {
        "details_match": None, "original_scene_preserved": None, "issues": [output["error"]],
    }
    assert "private data" not in output["error"]


@pytest.mark.parametrize("key", [
    "https://outside.test/foreign.png", f"assets/{uuid4()}/foreign.png",
    "assets/{tenant}/../foreign.png", "assets/{tenant}/foo.png?key=bar",
])
async def test_unscoped_or_invalid_snapshot_key_rejected_before_io(setup, key):
    setup.snapshot["reference_key"] = key.format(tenant=setup.tenant)
    with pytest.raises(ValueError, match="S3"):
        await setup.run()
    assert not setup.storage.reads
    setup.generator.generate_image.assert_not_awaited()


@pytest.mark.parametrize("problem", ["missing", "corrupt", "oversized"])
async def test_bad_input_raises_without_generation(setup, monkeypatch, problem):
    key = setup.reference_key
    if problem == "missing":
        del setup.storage.objects[key]
        expected = FileNotFoundError
    elif problem == "corrupt":
        setup.storage.objects[key] = b"not an image"
        expected = OSError
    else:
        monkeypatch.setattr(worker, "MAX_IMAGE_BYTES", 128)
        setup.storage.objects[key] = b"a" * 129
        expected = ValueError
    with pytest.raises(expected):
        await setup.run()
    assert not setup.storage.writes
    setup.generator.generate_image.assert_not_awaited()


@pytest.mark.parametrize("generation_error", [None, RuntimeError("generation unavailable")])
async def test_generation_failure_raises_instead_of_setting_review(setup, generation_error):
    generation = setup.generator.generate_image
    generation.side_effect = generation_error
    generation.return_value = b"broken"
    with pytest.raises(type(generation_error) if generation_error else OSError):
        await setup.run()
    assert not setup.storage.writes
    setup.auditor.structured_chat_completion.assert_not_awaited()


async def test_same_attempt_cannot_overwrite_and_next_attempt_uses_new_key(setup):
    original = photo("green")
    setup.storage.objects[setup.result_key] = original

    with pytest.raises(ClientError, match="PreconditionFailed"):
        await setup.run()
    assert setup.storage.objects[setup.result_key] == original
    setup.auditor.structured_chat_completion.assert_not_awaited()

    output = await setup.run(attempt=2)
    assert output["status"] == "ready"
    assert output["result_key"] == setup.result_key.removesuffix("-1.png") + "-2.png"
    assert setup.storage.objects[setup.result_key] == original

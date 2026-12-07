import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from json import dumps
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from kombu.exceptions import OperationalError
from PIL import Image
from sqlalchemy import event, select

from mediaforge.db import gallery_template_store, tables
from mediaforge.db.gallery_template_store import TEMPLATE_JOB_SOURCE
from mediaforge.db.job_store import JobStore
from mediaforge.gateway.dependencies import get_current_principal, get_job_store
from mediaforge.gateway.routers import gallery_templates
from mediaforge.models.job import BatchSubmitPayload, SkuInput, generation_slots
from mediaforge.models.tenant import Tenant, TenantPlan
from mediaforge.models.user import User
from mediaforge.orchestrator import dispatcher

PATH = "/api/v1/gallery/template-batches"
WORKSPACE, OTHER_WORKSPACE = uuid4(), uuid4()
ACTOR, OTHER_USER = uuid4(), uuid4()
SKU = "shared-sku"
TARGET_SKU = "new-product-sku"
TARGET_NAME = "新商品"
TARGET_CATEGORY = "鞋履"
UPLOAD_ID = "a" * 32
PUBLIC_BASE = "https://files.example.test/image-bucket"
DIRECTION = "保留主体，调整侧光"
jobs = tables.JobTable.__table__
assets = tables.AssetTable.__table__
job_items = tables.JobItemTable.__table__
batches = tables.GalleryTemplateBatchTable.__table__


def _source_payload(name="original", model="fast", *, sku_id=SKU) -> dict:
    sku = SkuInput(
        sku_id=sku_id,
        product_image_url=f"/api/v1/files/{name}.jpg",
        product_name=name,
        category="outerwear",
        product_photos={"front": f"/{name}-front.jpg", "detail": f"/{name}-detail.jpg"},
        slot_product_photos={
            "main_image:amazon": "front",
            "detail_page:pinduoduo:closeup": ["detail", "front"],
        },
        target_platforms=["amazon", "pinduoduo"],
        output_types=["main_image", "detail_page", "pdd_white_background"],
        skipped_image_slots=["detail_page:amazon:scene"],
        quality_retries=0,
        style_hint="unrelated styling",
        must_preserve="sleeve seams",
        color_variant="navy",
        image_size="4K",
        aspect_ratio="3:4",
        market="GB",
        presentation_mode="model_wear",
        model_preference="female",
        model_body_type="plus_size",
        reference_mode="specified",
        reference_fallback="strict",
        source_product_id="original-catalog-item",
        research_brief_id=uuid4(),
        ref_product_id="unrelated-catalog-item",
        ref_image_url="https://example.test/unrelated.jpg",
        ref_sku_id="unrelated-style",
        amazon_image_references={
            "main": {"image_url": "https://m.media-amazon.com/images/I/a.jpg"},
        },
    )
    payload = BatchSubmitPayload(
        skus=[sku], image_model=model, video_model="seedance", priority="high",
    )
    return payload.model_dump(mode="json")


async def _source_job(engine, payload, *, tenant=WORKSPACE, source="batch", status="done"):
    job_id = uuid4()
    async with engine.begin() as conn:
        await conn.execute(jobs.insert().values(
            job_id=job_id, tenant_id=tenant, created_by=OTHER_USER if tenant == WORKSPACE else None,
            total_skus=1, status=status, source=source, input_data=payload,
        ))
    return job_id


async def _asset(
    engine, job_id, *, tenant=WORKSPACE, status="success", output="main_image", platform="amazon",
    sku_id=SKU,
):
    asset_id = uuid4()
    async with engine.begin() as conn:
        await conn.execute(assets.insert().values(
            asset_id=asset_id, job_id=job_id, tenant_id=tenant, sku_id=sku_id, output_type=output,
            platform=platform, status=status,
            file_path=f"/api/v1/files/assets/{tenant}/{job_id}/{asset_id}.jpg",
            model_used="historical-provider-id",
        ))
    return asset_id


def _upload_key(tenant=WORKSPACE, *, upload_id=UPLOAD_ID, ext="png"):
    return f"uploads/{tenant}/{upload_id}.{ext}"


def _product(tenant=WORKSPACE, *, base="/api/v1/files", upload_id=UPLOAD_ID, ext="png"):
    return {
        "image_url": f"{base}/{_upload_key(tenant, upload_id=upload_id, ext=ext)}",
        "sku_id": TARGET_SKU,
        "product_name": TARGET_NAME,
        "category": TARGET_CATEGORY,
        "model_preference": "auto",
    }


def _image_bytes(image_format="PNG", *, animated=False):
    with Image.new("RGB", (32, 24), "red") as image, BytesIO() as out:
        if animated:
            with Image.new("RGB", image.size, "blue") as frame:
                image.save(out, format=image_format, save_all=True, append_images=[frame])
        else:
            image.save(out, format=image_format)
        return out.getvalue()


async def _submit(client, key, ids, direction=DIRECTION, *, product=None, **headers):
    return await client.post(
        PATH, headers={"Idempotency-Key": str(key), **headers},
        json={
            "asset_ids": [str(asset_id) for asset_id in ids],
            "direction": direction,
            "product": _product() if product is None else product,
        },
    )


async def _lookup(client, key, **headers):
    return await client.get(f"{PATH}/{key}/receipt", headers=headers)


async def _rows(engine, statement):
    async with engine.connect() as conn:
        return (await conn.execute(statement)).mappings().all()


@pytest.fixture
def upload_storage(monkeypatch):
    storage = Mock(get_internal=AsyncMock(return_value=_image_bytes()))
    monkeypatch.setattr(gallery_template_store, "get_storage", lambda: storage)
    monkeypatch.setattr(gallery_template_store, "get_settings", lambda: Mock(
        minio_public_base_url=f"{PUBLIC_BASE}/",
    ))
    return storage


@pytest_asyncio.fixture
async def endpoint(db_engine, redis_client, monkeypatch, upload_storage):
    store = JobStore(db_engine, redis_client)
    tenant = Tenant(tenant_id=WORKSPACE, name="workspace", plan=TenantPlan.pro)
    other_tenant = Tenant(tenant_id=OTHER_WORKSPACE, name="other", plan=TenantPlan.pro)
    async with db_engine.begin() as conn:
        await conn.execute(tables.TenantTable.__table__.insert(), [
            {"tenant_id": t.tenant_id, "name": t.name, "api_key_hash": "test"}
            for t in (tenant, other_tenant)
        ])
        await conn.execute(tables.UserTable.__table__.insert(), [
            {"user_id": user_id, "tenant_id": WORKSPACE, "email": f"{user_id}@example.test",
             "password_hash": "unused"}
            for user_id in (ACTOR, OTHER_USER)
        ])

    async def principal(request: Request):
        current_tenant = other_tenant if request.headers.get("workspace") == "other" else tenant
        user = User(
            user_id=OTHER_USER if request.headers.get("actor") == "other" else ACTOR,
            tenant_id=current_tenant.tenant_id,
            role=request.headers.get("role", "operator"), email="tester@example.test",
        )
        return user, current_tenant

    app = FastAPI()
    app.include_router(gallery_templates.router)
    app.dependency_overrides[get_current_principal] = principal
    app.dependency_overrides[get_job_store] = lambda: store
    broker = Mock()
    cost = AsyncMock()
    monkeypatch.setattr(dispatcher.process_sku, "apply_async", broker)
    monkeypatch.setattr(gallery_templates.CostTracker, "record", cost)
    monkeypatch.setattr("mediaforge.auth.tenant.get_engine", lambda: db_engine)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, store, tenant, broker, cost


async def test_five_templates_create_ordinary_target_product_jobs(endpoint, upload_storage):
    client, store, tenant, broker, cost = endpoint
    engine = store.engine
    source_a = await _source_job(engine, _source_payload("first", "fast"))
    other_sku = "another-source-sku"
    second_payload = _source_payload("second", "pro", sku_id=other_sku)
    second_source_sku = second_payload["skus"][0]
    del second_source_sku["product_image_url"]
    second_source_sku["slot_product_photos"] = {"obsolete-slot": "front"}
    source_b = await _source_job(engine, second_payload, status="partial_fail")
    selection = [
        (source_a, SKU, "fast", "main_image", "amazon"),
        (source_b, other_sku, "pro", "detail_page", "pinduoduo:closeup"),
        (source_a, SKU, "fast", "detail_page", "amazon:feature"),
        (source_a, SKU, "fast", "detail_page", "pinduoduo:scene"),
        (source_b, other_sku, "pro", "main_image", "pinduoduo"),
    ]
    ids = [
        await _asset(engine, s, sku_id=sku_id, output=o, platform=p)
        for s, sku_id, _, o, p in selection
    ]
    key = uuid4()

    # The first dispatch must see the whole batch, including the receipt, already committed.
    original_dispatch = gallery_templates.dispatch_job_items

    async def dispatch_after_commit(job_store, job_id, tenant_id, payload):
        receipts = await _rows(engine, select(batches).where(batches.c.idempotency_key == key))
        all_job_ids = [UUID(item["job_id"]) for item in receipts[0]["result"]["items"]]
        assert len(all_job_ids) == 5
        assert len(await _rows(engine, select(job_items).where(
            job_items.c.job_id.in_(all_job_ids),
        ))) == 5
        await original_dispatch(job_store, job_id, tenant_id, payload)

    with pytest.MonkeyPatch.context() as patch:
        checked_dispatch = AsyncMock(side_effect=dispatch_after_commit)
        patch.setattr(gallery_templates, "dispatch_job_items", checked_dispatch)
        checked_image = Mock(wraps=gallery_template_store._validate_image)
        patch.setattr(gallery_template_store, "_validate_image", checked_image)
        product = {**_product(), "model_preference": "male", "hide_model_face": True}
        response = await _submit(client, key, ids, product=product)
    assert response.status_code == 202, response.text
    items = response.json()["items"]
    assert [item["asset_id"] for item in items] == list(map(str, ids))
    assert len({UUID(item["job_id"]) for item in items}) == 5
    assert all(item["error"] is None for item in items)
    assert checked_dispatch.await_count == broker.call_count == cost.await_count == 5
    upload_storage.get_internal.assert_awaited_once_with(_upload_key(), max_bytes=16 * 1024 * 1024)
    checked_image.assert_called_once_with(upload_storage.get_internal.return_value, "PNG")

    for item, selected, call in zip(items, selection, broker.call_args_list, strict=True):
        _, template_sku, alias, output, platform = selected
        row = await store.get_job(item["job_id"])
        assert row["source"] == TEMPLATE_JOB_SOURCE and row["total_skus"] == 1
        assert row["created_by"] == ACTOR and row["tenant_id"] == tenant.tenant_id
        payload = BatchSubmitPayload.model_validate(row["input_data"])
        assert payload.image_model == alias and payload.priority == "high"
        assert payload.video_model == "veo"
        sku, = payload.skus
        assert sku.sku_id == TARGET_SKU and sku.sku_id != template_sku
        assert (sku.product_name, sku.category) == (TARGET_NAME, TARGET_CATEGORY)
        assert sku.product_image_url == f"/api/v1/files/{_upload_key()}"
        assert not sku.product_photos and not sku.slot_product_photos
        planned = generation_slots(sku.target_platforms, sku.output_types, sku.skipped_image_slots)
        assert planned == [(output, platform)]
        expected_skips = 2 if output == "detail_page" else 0
        assert len(sku.skipped_image_slots) == expected_skips
        assert (sku.quality_retries, sku.image_size, sku.aspect_ratio, sku.market) == (
            1, "4K", "3:4", "GB",
        )
        assert (sku.must_preserve, sku.color_variant) == ("", "")
        assert (sku.presentation_mode, sku.model_preference, sku.model_body_type) == (
            "auto", "male", "auto",
        )
        assert row["input_data"]["skus"][0]["gallery_hide_model_face"] is True
        assert sku.reference_mode == "none" and sku.reference_fallback == "auto"
        assert not sku.amazon_image_references
        assert sku.source_product_id is sku.research_brief_id is sku.style_hint is None
        assert sku.ref_product_id is sku.ref_sku_id is sku.ref_image_url is None
        assert sku.gallery_reference_asset_id == UUID(item["asset_id"])
        assert sku.gallery_reference_direction == DIRECTION
        job_item, = await store.get_job_items(item["job_id"])
        assert job_item["sku_id"] == TARGET_SKU and job_item["status"] == "queued"
        assert call.kwargs["args"] == [
            item["job_id"], str(WORKSPACE), sku.model_dump(mode="json"), alias, "veo",
        ]
        assert call.kwargs["queue"] == "high"
    assert all(call.args[2][0]["count"] == 1 for call in cost.await_args_list)


async def test_invalid_assets_and_models_report_per_item_without_disclosure(endpoint):
    client, store, tenant, broker, _ = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    foreign = await _source_job(engine, _source_payload(), tenant=OTHER_WORKSPACE)
    demo = await _source_job(engine, _source_payload(), source="demo")
    legacy = await _source_job(engine, {"skus": [{"sku_id": SKU}], "image_model": "fast"})
    blocked_model = await _source_job(engine, _source_payload(model="pro"))
    tenant.quotas.allowed_models = ["fast"]
    unknown = uuid4()
    unusable = [
        await _asset(engine, source, tenant=OTHER_WORKSPACE),
        await _asset(engine, foreign),
        await _asset(engine, source, status="failed"),
        await _asset(engine, demo),
        unknown,
    ]
    unsupported = [
        await _asset(engine, source, output="pdd_white_background", platform="pinduoduo"),
        await _asset(engine, source, output="detail_page", platform="amazon"),
        await _asset(engine, source, output="detail_page", platform="amazon:scene"),
    ]
    valid = await _asset(engine, source, platform="pinduoduo")
    ids = [
        *unusable, valid, *unsupported,
        await _asset(engine, legacy), await _asset(engine, blocked_model),
    ]
    response = await _submit(client, uuid4(), ids, role="admin")
    assert response.status_code == 202, response.text
    items = response.json()["items"]
    assert [item["asset_id"] for item in items] == list(map(str, ids))
    assert {item["error"] for item in items[:len(unusable)]} == {items[4]["error"]}
    assert items[4]["error"]
    assert items[5]["error"] is None and UUID(items[5]["job_id"])
    assert all(item["error"] and item["job_id"] is None for i, item in enumerate(items) if i != 5)
    assert len({items[i]["error"] for i in (4, 6, 9, 10)}) == 4
    assert broker.call_count == 1


async def test_concurrent_duplicate_replays_before_live_resolution(endpoint, upload_storage):
    client, store, tenant, broker, cost = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    valid, missing, key = await _asset(engine, source), uuid4(), uuid4()
    first, concurrent = await asyncio.gather(
        _submit(client, key, [valid, missing]), _submit(client, key, [valid, missing]),
    )
    assert first.status_code == concurrent.status_code == 202
    assert first.json() == concurrent.json()
    assert first.json()["items"][1]["job_id"] is None
    assert broker.call_count == cost.await_count == 1
    async with engine.begin() as conn:
        await conn.execute(assets.delete().where(assets.c.asset_id == valid))
    tenant.quotas.max_skus_per_job = 1
    upload_storage.get_internal.side_effect = TimeoutError("object storage is down")
    alias_product = {**_product(base=PUBLIC_BASE), "hide_model_face": False}
    for field in ("image_url", "sku_id", "product_name", "category"):
        alias_product[field] = f" {alias_product[field]} "
    replay = await _submit(client, key, [valid, missing], product=alias_product)
    assert replay.status_code == 202 and replay.json() == first.json()
    assert (await _submit(client, key, [valid, missing], "different")).status_code == 409
    assert (await _submit(client, key, [missing, valid])).status_code == 409
    for changed_product in (
        _product(upload_id="b" * 32),
        {**_product(), "sku_id": "different-sku"},
        {**_product(), "product_name": "different product"},
        {**_product(), "category": "different category"},
        {**_product(), "model_preference": "female"},
        {**_product(), "hide_model_face": True},
    ):
        conflict = await _submit(client, key, [valid, missing], product=changed_product)
        assert conflict.status_code == 409, conflict.text
    receipt, = await _rows(engine, select(batches))
    assert receipt["result"] == first.json() and len(receipt["request_digest"]) == 64
    assert len(await _rows(engine, select(jobs).where(jobs.c.source == TEMPLATE_JOB_SOURCE))) == 1
    assert broker.call_count == cost.await_count == 1
    upload_storage.get_internal.assert_awaited_once()


async def test_legacy_digest_requires_omitted_preference_and_hiding_off(endpoint, upload_storage):
    client, store, _, broker, cost = endpoint
    asset_id, key = uuid4(), uuid4()
    product = _product()
    del product["model_preference"]
    digest = sha256(dumps({
        "asset_ids": [str(asset_id)], "direction": DIRECTION, "product": product,
    }, sort_keys=True).encode("utf-8")).hexdigest()
    result = {"items": [{"asset_id": str(asset_id), "job_id": str(uuid4()), "error": None}]}
    async with store.engine.begin() as conn:
        await conn.execute(batches.insert().values(
            tenant_id=WORKSPACE, created_by=ACTOR, idempotency_key=key,
            request_digest=digest, result=result, created_at=datetime.now(UTC),
        ))

    for replay_product in (product, {**product, "hide_model_face": False}):
        response = await _submit(client, key, [asset_id], product=replay_product)
        assert response.status_code == 202 and response.json() == result
    for changed_product in (_product(), {**product, "hide_model_face": True}):
        response = await _submit(client, key, [asset_id], product=changed_product)
        assert response.status_code == 409, response.text
    null_product = {**product, "model_preference": None}
    null_response = await _submit(client, key, [asset_id], product=null_product)
    assert null_response.status_code == 422, null_response.text
    receipt, = await _rows(store.engine, select(batches))
    assert receipt["request_digest"] == digest and receipt["result"] == result
    assert await _rows(store.engine, select(jobs)) == []
    upload_storage.get_internal.assert_not_awaited()
    broker.assert_not_called()
    cost.assert_not_awaited()


@pytest.mark.parametrize(("face_option", "preference", "hidden"), [
    ({}, "female", False),
    ({"hide_model_face": False}, "male", False),
    ({"hide_model_face": True}, "auto", True),
])
async def test_new_batch_requires_confirmed_preference_before_side_effects(
    endpoint, upload_storage, face_option, preference, hidden,
):
    client, store, _, broker, cost = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    asset_id, key = await _asset(engine, source), uuid4()
    product = {**_product(), **face_option}
    del product["model_preference"]

    response = await _submit(client, key, [asset_id], product=product)
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == gallery_template_store.MISSING_MODEL_PREFERENCE
    assert await _rows(engine, select(batches)) == []
    assert await _rows(engine, select(jobs).where(jobs.c.source == TEMPLATE_JOB_SOURCE)) == []
    assert await _rows(engine, select(job_items)) == []
    upload_storage.get_internal.assert_not_awaited()
    broker.assert_not_called()
    cost.assert_not_awaited()

    confirmed_product = {**product, "model_preference": preference}
    retry = await _submit(client, key, [asset_id], product=confirmed_product)
    assert retry.status_code == 202, retry.text
    job = await store.get_job(retry.json()["items"][0]["job_id"])
    sku, = job["input_data"]["skus"]
    assert sku["presentation_mode"] == "auto"
    assert sku["model_preference"] == preference and sku["gallery_hide_model_face"] is hidden
    upload_storage.get_internal.assert_awaited_once()
    broker.assert_called_once()
    cost.assert_awaited_once()


async def test_idempotency_key_is_scoped_to_both_actor_and_workspace(endpoint):
    client, store, _, broker, _ = endpoint
    source = await _source_job(store.engine, _source_payload())
    valid, key = await _asset(store.engine, source), uuid4()
    first = await _submit(client, key, [valid])
    assert (await _lookup(client, key, role="reviewer")).status_code == 403
    for scope in ({"actor": "other", "role": "admin"}, {"workspace": "other"}):
        scoped_miss = await _lookup(client, key, **scope)
        unknown_key = await _lookup(client, uuid4(), **scope)
        assert scoped_miss.status_code == unknown_key.status_code == 404
        assert scoped_miss.json() == unknown_key.json()
    second = await _submit(client, key, [valid], actor="other")
    foreign = await _submit(
        client, key, [valid], workspace="other", product=_product(OTHER_WORKSPACE),
    )
    assert first.status_code == second.status_code == foreign.status_code == 202
    ids = [response.json()["items"][0]["job_id"] for response in (first, second, foreign)]
    assert ids[0] and ids[1] and ids[0] != ids[1] and ids[2] is None
    for submitted, scope in (
        (first, {}), (second, {"actor": "other"}), (foreign, {"workspace": "other"}),
    ):
        receipt = await _lookup(client, key, **scope)
        assert receipt.status_code == 200 and receipt.json() == submitted.json()
    assert broker.call_count == 2


async def test_lookup_reads_original_receipt_after_trash_without_creating_work(
    endpoint, upload_storage,
):
    client, store, _, broker, cost = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    valid, key, unused_key = await _asset(engine, source), uuid4(), uuid4()
    original = await _submit(client, key, [valid])
    assert original.status_code == 202 and original.json()["items"][0]["job_id"]
    async with engine.begin() as conn:
        await conn.execute(tables.GalleryTrashItemTable.__table__.insert().values(
            tenant_id=WORKSPACE, kind="generated", image_id=valid, deleted_at=datetime.now(UTC),
        ))

    upload_storage.get_internal.side_effect = TimeoutError("object storage is down")
    receipt = await _lookup(client, key)
    assert receipt.status_code == 200 and receipt.json() == original.json()
    assert receipt.headers["cache-control"] == "private, no-store"
    missing = await _lookup(client, unused_key)
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "template_batch_receipt_not_found"
    assert missing.headers["cache-control"] == "private, no-store"
    assert (await _lookup(client, "not-a-uuid")).status_code == 422

    saved, = await _rows(engine, select(batches))
    assert saved["idempotency_key"] == key and saved["result"] == original.json()
    assert len(await _rows(engine, select(jobs).where(jobs.c.source == TEMPLATE_JOB_SOURCE))) == 1
    assert len(await _rows(engine, select(job_items))) == 1
    broker.assert_called_once()
    cost.assert_awaited_once()
    upload_storage.get_internal.assert_awaited_once()

    upload_storage.get_internal.side_effect = None
    new = await _submit(client, unused_key, [valid])
    assert new.status_code == 202
    assert new.json() == {"items": [{
        "asset_id": str(valid), "job_id": None, "error": gallery_template_store.UNAVAILABLE_ASSET,
    }]}
    broker.assert_called_once()
    cost.assert_awaited_once()


async def test_request_validation_role_and_whole_selection_quota(endpoint, upload_storage):
    client, store, tenant, broker, _ = endpoint
    asset_id, key = str(uuid4()), str(uuid4())
    valid = {"asset_ids": [asset_id], "direction": "", "product": _product()}
    idem = {"Idempotency-Key": key}
    for body, headers in (
        (valid, {}),
        (valid, {"Idempotency-Key": "not-a-uuid"}),
        ({**valid, "asset_ids": []}, idem),
        ({**valid, "asset_ids": [asset_id, asset_id.upper()]}, idem),
        ({**valid, "asset_ids": [str(uuid4()) for _ in range(13)]}, idem),
        ({**valid, "direction": "x" * 501}, idem),
        ({**valid, "direction": 500}, idem),
        ({**valid, "direction": "text\x00"}, idem),
        ({**valid, "image_url": "https://example.test/a"}, idem),
        ({"asset_ids": [asset_id], "direction": ""}, idem),
        ({**valid, "product": None}, idem),
        ({**valid, "product": {}}, idem),
    ):
        assert (await client.post(PATH, json=body, headers=headers)).status_code == 422
    for field, invalid in (
        ("sku_id", 1234), ("sku_id", "x" * 256), ("sku_id", "   "), ("sku_id", "sku\x00"),
        ("product_name", True), ("product_name", "x" * 256), ("product_name", "\t"),
        ("category", []), ("category", "x" * 101), ("category", ""),
        ("image_url", 1234), ("image_url", "x" * 2049),
        ("model_preference", None), ("model_preference", "no_face"),
        ("model_preference", " auto "), ("model_preference", True),
        ("hide_model_face", None), ("hide_model_face", "false"), ("hide_model_face", 1),
        ("product_photos", {"front": _product()["image_url"]}),
    ):
        response = await _submit(client, key, [asset_id], product={**_product(), field: invalid})
        assert response.status_code == 422, response.text
    assert (await _submit(client, key, [asset_id], role="reviewer")).status_code == 403
    tenant.quotas.max_skus_per_job = 1
    response = await _submit(client, key, [asset_id, uuid4()])
    assert response.status_code == 422 and "max_skus_per_job" in response.json()["detail"]
    assert await _rows(store.engine, select(batches)) == []
    upload_storage.get_internal.assert_not_awaited()
    broker.assert_not_called()


@pytest.mark.parametrize("url", [
    f"https://example.test/{_upload_key()}",
    f"//files.example.test/image-bucket/{_upload_key()}",
    f"{PUBLIC_BASE}-other/{_upload_key()}",
    _upload_key(),
    _product(OTHER_WORKSPACE)["image_url"],
    f"/api/v1/files/assets/{WORKSPACE}/{UPLOAD_ID}.png",
    f"/api/v1/files/rag/products/{WORKSPACE}/{UPLOAD_ID}.png",
    _product(upload_id=UPLOAD_ID.upper())["image_url"],
    _product(upload_id=f"%61{UPLOAD_ID[1:]}")["image_url"],
    _product(upload_id="a" * 31)["image_url"],
    _product(ext="jpeg")["image_url"],
    _product(ext="mp4")["image_url"],
    f"/api/v1/files/../{_upload_key()}",
    f"{_product()['image_url']}?signature=untrusted",
    f"{_product()['image_url']}#fragment",
])
async def test_untrusted_product_url_is_rejected_without_reading_storage(
    endpoint, upload_storage, url,
):
    client, store, _, broker, _ = endpoint
    response = await _submit(client, uuid4(), [uuid4()], product={**_product(), "image_url": url})
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == gallery_template_store.INVALID_PRODUCT_URL
    upload_storage.get_internal.assert_not_awaited()
    assert await _rows(store.engine, select(batches)) == []
    broker.assert_not_called()


@pytest.mark.parametrize(("case", "ext", "status"), [
    ("missing", "png", 404),
    ("transient-failure", "png", 503),
    ("too-many-bytes", "png", 422),
    ("undecodable", "png", 422),
    ("wrong-format", "jpg", 422),
    ("corrupt-jpeg", "jpg", 422),
    ("animated", "png", 422),
    ("too-many-pixels", "png", 422),
])
async def test_bad_product_upload_rolls_back_the_entire_batch(
    endpoint, upload_storage, monkeypatch, case, ext, status,
):
    client, store, _, broker, _ = endpoint
    source = await _source_job(store.engine, _source_payload())
    valid, key = await _asset(store.engine, source), uuid4()
    read = upload_storage.get_internal
    if case == "missing":
        read.return_value = None
    elif case == "transient-failure":
        read.side_effect = TimeoutError("internal storage detail")
    elif case == "too-many-bytes":
        read.side_effect = ValueError("Stored object exceeds byte limit")
    elif case == "undecodable":
        read.return_value = b"not a real PNG"
    elif case == "corrupt-jpeg":
        read.return_value = _image_bytes("JPEG")[:-2]
    elif case == "animated":
        read.return_value = _image_bytes(animated=True)
    elif case == "too-many-pixels":
        monkeypatch.setattr(gallery_template_store, "MAX_PRODUCT_IMAGE_PIXELS", 32 * 24 - 1)
    response = await _submit(client, key, [valid], product=_product(ext=ext))
    assert response.status_code == status, response.text
    expected_details = {
        404: gallery_template_store.MISSING_PRODUCT_IMAGE,
        422: gallery_template_store.INVALID_PRODUCT_IMAGE,
        503: gallery_template_store.PRODUCT_STORAGE_UNAVAILABLE,
    }
    assert response.json()["detail"] == expected_details[status]
    read.assert_awaited_once_with(_upload_key(ext=ext), max_bytes=16 * 1024 * 1024)
    assert await _rows(store.engine, select(batches)) == []
    assert await _rows(store.engine, select(jobs).where(jobs.c.source == TEMPLATE_JOB_SOURCE)) == []
    assert await _rows(store.engine, select(job_items)) == []
    broker.assert_not_called()

    monkeypatch.setattr(gallery_template_store, "MAX_PRODUCT_IMAGE_PIXELS", 20_000_000)
    read.side_effect = None
    read.return_value = _image_bytes("JPEG" if ext == "jpg" else "PNG")
    retry = await _submit(client, key, [valid], product=_product(ext=ext))
    assert retry.status_code == 202, retry.text
    assert UUID(retry.json()["items"][0]["job_id"])
    broker.assert_called_once()


async def test_webp_accepts_configured_upload_prefix_and_queues_internal_url(
    endpoint, upload_storage,
):
    client, store, _, _, _ = endpoint
    upload_storage.get_internal.return_value = _image_bytes("WEBP")
    source = await _source_job(store.engine, _source_payload())
    selected, key = await _asset(store.engine, source), uuid4()
    product = _product(base=PUBLIC_BASE, ext="webp")
    del product["category"]
    response = await _submit(client, key, [selected], direction="", product=product)
    assert response.status_code == 202, response.text
    job = await store.get_job(response.json()["items"][0]["job_id"])
    sku, = BatchSubmitPayload.model_validate(job["input_data"]).skus
    assert sku.category == "服装"
    assert sku.product_image_url == f"/api/v1/files/{_upload_key(ext='webp')}"
    replay = await _submit(client, key, [selected], "", product={**product, "category": "服装", "image_url": sku.product_image_url})
    assert replay.status_code == 202 and replay.json() == response.json()
    upload_storage.get_internal.assert_awaited_once()


async def test_database_failure_rolls_back_receipt_and_ordinary_jobs(endpoint):
    client, store, _, broker, _ = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    selected, key = await _asset(engine, source), uuid4()

    def fail_item_write(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO job_items"):
            raise RuntimeError("simulated durable item insert failure")

    event.listen(engine.sync_engine, "before_cursor_execute", fail_item_write)
    try:
        with pytest.raises(RuntimeError, match="simulated durable item insert failure"):
            await _submit(client, key, [selected])
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", fail_item_write)
    assert await _rows(engine, select(batches)) == []
    assert await _rows(engine, select(jobs).where(jobs.c.source == TEMPLATE_JOB_SOURCE)) == []
    broker.assert_not_called()
    assert (await _submit(client, key, [selected])).status_code == 202


@pytest.mark.parametrize(("error_type", "state"), [
    (OperationalError, "dispatch_unknown"),
    (RuntimeError, "dispatching"),
])
async def test_dispatch_failure_keeps_job_eligible_for_beat_recovery(endpoint, error_type, state):
    client, store, _, broker, cost = endpoint
    engine = store.engine
    source = await _source_job(engine, _source_payload())
    first = await _asset(engine, source)
    second = await _asset(engine, source, platform="pinduoduo")
    broker.side_effect = [error_type("broker unavailable"), None]
    key = uuid4()
    response = await _submit(client, key, [first, second])
    assert response.status_code == 202, response.text
    failed_ack, queued = response.json()["items"]
    job_id = failed_ack["job_id"]
    assert UUID(job_id) and failed_ack["error"] == gallery_templates.DISPATCH_WARNING
    assert UUID(queued["job_id"]) and queued["error"] is None
    assert broker.call_count == cost.await_count == 2
    uncertain, = await store.get_job_items(job_id)
    assert uncertain["status"] == state
    assert (await _submit(client, key, [first, second])).json() == response.json()
    receipt = await _lookup(client, key)
    assert receipt.status_code == 200 and receipt.json() == response.json()
    assert broker.call_count == cost.await_count == 2

    async with engine.begin() as conn:
        await conn.execute(job_items.update().where(job_items.c.job_id == UUID(job_id)).values(
            updated_at=datetime.now(UTC) - timedelta(minutes=5),
        ))
    recoverable, = await store.list_undispatched_jobs(datetime.now(UTC) - timedelta(minutes=2))
    assert str(recoverable["job_id"]) == job_id
    broker.side_effect = None
    await dispatcher.dispatch_job_items(
        store, job_id, str(recoverable["tenant_id"]),
        BatchSubmitPayload.model_validate(recoverable["input_data"]),
    )
    recovered, = await store.get_job_items(job_id)
    assert recovered["status"] == "queued"
    assert broker.call_args_list[0].kwargs["task_id"] == broker.call_args.kwargs["task_id"]

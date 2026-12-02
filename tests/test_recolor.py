import json
from datetime import timedelta
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from PIL import Image
from sqlalchemy import select, update

from mediaforge.db import tables
from mediaforge.db.recolor_store import RecolorStore, assets, products, request_hash, versions
from mediaforge.gateway import dependencies
from mediaforge.gateway.routers import gallery as gallery_api
from mediaforge.gateway.routers import recolor as api
from mediaforge.models.recolor import RecolorCreate
from mediaforge.models.tenant import Tenant, TenantPlan
from mediaforge.models.user import User
from mediaforge.orchestrator import recolor as runner
from mediaforge.workers.openrouter_client import OpenRouterClient

ROOT = "/api/v1/recolor/jobs"


def png(color):
    data = BytesIO()
    Image.new("RGB", (6, 8), color).save(data, "PNG")
    return data.getvalue()


class Storage:
    public_base_url = ""
    endpoint_url = "http://localhost:9000"
    bucket = "mediaforge"

    def __init__(self):
        self.objects = {}
        self.reads = []

    async def get_internal(self, key):
        self.reads.append(key)
        return self.objects.get(key)

    async def put_internal(self, key, data, content_type):
        self.objects[key] = data


class Provider:
    def __init__(self):
        self.calls = []
        self.invalid = False

    def model_name(self, alias):
        return f"test/{alias}"

    async def generate_image(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return b"invalid" if self.invalid else png("blue")


@pytest_asyncio.fixture
async def setup(db_engine, monkeypatch):
    tenant, other = uuid4(), uuid4()
    user_id = uuid4()
    source_job_id = uuid4()
    front_asset_id, back_asset_id = uuid4(), uuid4()
    async with db_engine.begin() as conn:
        await conn.execute(
            tables.TenantTable.__table__.insert(),
            [
                {"tenant_id": value, "name": "Workspace", "api_key_hash": "test"}
                for value in (tenant, other)
            ],
        )
        await conn.execute(
            products.insert(),
            [
                {
                    "document_id": "blue-target",
                    "tenant_id": tenant,
                    "visibility": "private",
                    "sku_code": "BLUE",
                    "source_type": "user_upload",
                    "color": "蓝色",
                    "image_url": f"/api/v1/files/rag/products/{tenant}/blue.png",
                    "gallery_image_urls": ["original-gallery"],
                },
                {
                    "document_id": "foreign-target",
                    "tenant_id": other,
                    "visibility": "private",
                    "sku_code": "BLUE-X",
                    "source_type": "user_upload",
                    "color": "蓝色",
                    "image_url": f"/api/v1/files/rag/products/{other}/blue.png",
                    "gallery_image_urls": [],
                },
            ],
        )
        await conn.execute(
            tables.JobTable.__table__.insert().values(
                job_id=source_job_id,
                tenant_id=tenant,
                source="batch",
                status="done",
                total_skus=1,
                input_data={},
            )
        )
        await conn.execute(
            assets.insert(),
            [
                {
                    "asset_id": front_asset_id,
                    "job_id": source_job_id,
                    "tenant_id": tenant,
                    "sku_id": "SKU-1",
                    "output_type": "main_image",
                    "model_used": "test",
                    "file_path": f"http://localhost:9000/mediaforge/generated/{tenant}/front.png",
                    "status": tables.AssetStatus.success,
                },
                {
                    "asset_id": back_asset_id,
                    "job_id": source_job_id,
                    "tenant_id": tenant,
                    "sku_id": "SKU-1",
                    "output_type": "detail_page",
                    "model_used": "test",
                    "file_path": f"http://localhost:9000/mediaforge/generated/{tenant}/back.png",
                    "status": tables.AssetStatus.success,
                },
            ],
        )
    storage, provider, store = Storage(), Provider(), RecolorStore(db_engine)
    storage.objects = {
        f"uploads/{tenant}/back.png": png("gray"),
        f"uploads/{tenant}/blue.png": png("blue"),
        f"uploads/{tenant}/red.png": png("red"),
        f"rag/products/{tenant}/blue.png": png("white"),
        f"generated/{tenant}/front.png": png("white"),
        f"generated/{tenant}/back.png": png("gray"),
    }

    async def provider_for(tenant_id, alias):
        assert tenant_id == tenant
        return provider

    async def principal(request: Request):
        workspace = other if request.headers.get("workspace") == "other" else tenant
        return User(
            user_id=user_id,
            tenant_id=workspace,
            email="test@example.com",
            role=request.headers.get("role", "admin"),
        ), Tenant(tenant_id=workspace, name="Workspace", plan=TenantPlan.starter)

    app = FastAPI()
    app.include_router(api.router)
    app.include_router(gallery_api.router)
    app.dependency_overrides[api.get_recolor_store] = lambda: store
    app.dependency_overrides[gallery_api.get_gallery_engine] = lambda: db_engine
    app.dependency_overrides[dependencies.get_current_principal] = principal
    monkeypatch.setattr(api, "get_storage", lambda: storage)
    monkeypatch.setattr(runner, "get_storage", lambda: storage)
    monkeypatch.setattr(runner, "image_client", provider_for)
    url = runner.workspace_file_url
    payload = {
        "name": "换色",
        "source_job_id": str(source_job_id),
        "trial_slot_id": "front",
        "must_preserve": "keep logo",
        "slots": [
            {"id": "front", "name": "正面", "source_asset_id": str(front_asset_id)},
            {"id": "back", "name": "背面", "source_asset_id": str(back_asset_id)},
        ],
        "colors": [
            {"id": name, "name": color, "reference_url": url(f"uploads/{tenant}/{name}.png")}
            for name, color in [("blue", "蓝色"), ("red", "红色")]
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, store, storage, provider, payload


@pytest_asyncio.fixture
async def cross_task_setup(setup):
    client, store, storage, provider, legacy = setup
    payload = {key: value for key, value in legacy.items() if key != "source_job_id"}
    payload["colors"] = legacy["colors"][:1]
    first_job, second_job = legacy["source_job_id"], uuid4()
    source_jobs = tables.JobTable.__table__
    async with store.engine.begin() as conn:
        tenant = await conn.scalar(
            select(source_jobs.c.tenant_id).where(source_jobs.c.job_id == UUID(first_job))
        )
        await conn.execute(
            source_jobs.insert().values(
                job_id=second_job,
                tenant_id=tenant,
                source="batch",
                status="done",
                total_skus=1,
                input_data={},
            )
        )
        extra_slots = []
        for shot, color in [("side", "pink"), ("detail", "purple")]:
            asset_id = uuid4()
            file_path = f"generated/{tenant}/{shot}.png"
            await conn.execute(
                assets.insert().values(
                    asset_id=asset_id,
                    job_id=second_job,
                    tenant_id=tenant,
                    sku_id="SKU-1",
                    output_type="detail_page",
                    model_used="test",
                    file_path=file_path,
                    status=tables.AssetStatus.success,
                )
            )
            storage.objects[file_path] = png(color)
            extra_slots.append({"id": shot, "name": shot, "source_asset_id": str(asset_id)})
    front, back = legacy["slots"]
    side, detail = extra_slots
    payload["slots"] = [front, side, back, detail]
    return client, store, storage, provider, payload, first_job, str(second_job)


async def post(client, route, key, data=None, expected=202, **headers):
    response = await client.post(route, json=data, headers={"Idempotency-Key": key, **headers})
    assert response.status_code == expected, response.text
    return response.json()


async def review(
    client, job, version, key, *, decision="approved", final=False, expected=200, role="reviewer"
):
    response = await client.put(
        f"{job}/versions/{version}/review",
        headers={"Idempotency-Key": key, "role": role},
        json={
            "decision": decision,
            "final": final,
            "reasons": [] if decision == "approved" else ["color"],
        },
    )
    assert response.status_code == expected, response.text
    return response.json()


@pytest.mark.asyncio
async def test_cross_task_recolor_snapshots_and_batches_against_one_final_trial(cross_task_setup):
    client, store, storage, provider, payload, first_job, second_job = cross_task_setup
    payload = {**payload, "confirm_same_product": True}
    created = await post(client, ROOT, "cross-task", payload, 201)
    snapshot = created["snapshot"]
    assert snapshot["source_job_id"] is None
    assert snapshot["source_job_ids"] == [first_job, second_job]
    assert snapshot["source_sku_id"] == "SKU-1"
    assert [slot["source_job_id"] for slot in snapshot["slots"]] == [first_job, second_job] * 2
    assert [slot["source_asset_id"] for slot in snapshot["slots"]] == [
        slot["source_asset_id"] for slot in payload["slots"]
    ]
    for key in list(storage.objects):
        if key.startswith("generated/"):
            del storage.objects[key]
    assert await post(client, ROOT, "cross-task", payload, 201) == created
    await post(client, ROOT, "cross-task", {**payload, "confirm_same_product": False}, 409)

    job = f"{ROOT}/{created['id']}"
    (trial,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    await runner.generate_version(store, UUID(trial))
    await review(client, job, trial, "final-trial", final=True)
    batch = await post(client, f"{job}/generate", "batch", {})
    assert len(batch["version_ids"]) == 3
    assert batch["existing_slots"] == [{"color_id": "blue", "slot_id": "front", "source": "trial"}]
    assert await post(client, f"{job}/generate", "batch", {}) == batch
    assert (await post(client, f"{job}/generate", "batch-again", {}))["version_ids"] == []
    rows = (await client.get(job)).json()["versions"]
    images = {row["id"]: row for row in rows if row["kind"] == "image"}
    assert set(images) == set(batch["version_ids"])
    assert {row["slot_id"] for row in images.values()} == {"side", "back", "detail"}
    source_colors = {"side": "pink", "back": "gray", "detail": "purple"}
    for identifier, row in images.items():
        assert row["status"] == "queued" and row["trial_version_id"] == trial
        await runner.generate_version(store, UUID(identifier))
        call = provider.calls[-1][1]
        assert call["product_image_path"] == png(source_colors[row["slot_id"]])
        assert call["additional_product_images"] == (("approved color trial", png("blue")),)
    assert len(provider.calls) == 4
    assert provider.calls[0][1]["product_image_path"] == png("white")


@pytest.mark.asyncio
async def test_cross_task_confirmation_legacy_filter_and_duplicate_sources(cross_task_setup):
    client, _, storage, _, payload, first_job, _ = cross_task_setup
    await post(client, ROOT, "unconfirmed", payload, 422)
    confirmed = {**payload, "confirm_same_product": True}
    await post(client, ROOT, "legacy-mismatch", {**confirmed, "source_job_id": first_job}, 422)
    first, *others = payload["slots"]
    repeated = {**others[0], "source_asset_id": first["source_asset_id"]}
    await post(client, ROOT, "duplicate", {**confirmed, "slots": [first, repeated]}, 422)
    assert storage.reads == []

    single_task = {**payload, "slots": [first]}
    snapshot = (await post(client, ROOT, "single-task", single_task, 201))["snapshot"]
    assert snapshot["source_job_id"] == first_job
    assert snapshot["source_job_ids"] == [first_job]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["foreign-job", "foreign-asset", "demo", "mixed-sku"])
async def test_cross_task_rejects_ineligible_sources(cross_task_setup, invalid):
    client, store, storage, _, payload, _, second_job = cross_task_setup
    source_jobs = tables.JobTable.__table__
    tenants = tables.TenantTable.__table__
    job_id = UUID(second_job)
    async with store.engine.begin() as conn:
        own = await conn.scalar(
            select(source_jobs.c.tenant_id).where(source_jobs.c.job_id == job_id)
        )
        other = await conn.scalar(select(tenants.c.tenant_id).where(tenants.c.tenant_id != own))
        job_update = update(source_jobs).where(source_jobs.c.job_id == job_id)
        asset_update = update(assets).where(assets.c.job_id == job_id)
        await conn.execute(
            {
                "foreign-job": job_update.values(tenant_id=other),
                "foreign-asset": asset_update.values(tenant_id=other),
                "demo": job_update.values(source="demo"),
                "mixed-sku": asset_update.values(sku_id="SKU-OTHER"),
            }[invalid]
        )
    await post(client, ROOT, invalid, {**payload, "confirm_same_product": True}, 422)
    assert storage.reads == []


@pytest.mark.asyncio
async def test_legacy_create_hash_still_replays_with_default_confirmation(setup):
    client, store, storage, _, payload = setup
    old_request = RecolorCreate.model_validate(payload).model_dump(
        mode="json", exclude={"confirm_same_product"}
    )
    tenant = UUID(next(key.split("/")[1] for key in storage.objects if key.startswith("uploads/")))
    prior = await store.create(
        job_id=uuid4(),
        tenant_id=tenant,
        user_id=uuid4(),
        key="legacy-key",
        digest=request_hash(old_request),
        snapshot={**old_request, "schema_version": 1},
    )
    replay = await post(client, ROOT, "legacy-key", payload, 201)
    assert replay["id"] == str(prior["id"])
    explicit = {**payload, "confirm_same_product": False}
    assert await post(client, ROOT, "legacy-key", explicit, 201) == replay
    assert storage.reads == []


@pytest.mark.asyncio
async def test_superseded_final_trial_cannot_satisfy_batch_gate(setup):
    client, store, _, _, payload = setup
    created = await post(client, ROOT, "create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (first,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    await runner.generate_version(store, UUID(first))
    await review(client, job, first, "final", final=True)
    (second,) = (await post(client, f"{job}/versions/{first}/redo", "retry", {}))["version_ids"]

    selection = {"color_ids": ["blue"], "slot_ids": ["front"]}
    blocked = await post(client, f"{job}/generate", "blocked", selection, 409)
    assert blocked["detail"]["color_ids"] == ["blue"]
    await runner.generate_version(store, UUID(second))
    await review(client, job, second, "current-approved")
    batch = await post(client, f"{job}/generate", "current-batch", selection)
    assert batch["existing_slots"] == []
    (identifier,) = batch["version_ids"]
    rows = (await client.get(job)).json()["versions"]
    image = next(row for row in rows if row["id"] == identifier)
    assert image["trial_version_id"] == second


@pytest.mark.asyncio
async def test_trial_gate_redo_export_and_gallery(setup):
    client, store, storage, provider, payload = setup
    created = await post(client, ROOT, "create", payload, 201, role="operator")
    job = f"{ROOT}/{created['id']}"
    assert created["snapshot"]["source_job_id"] == payload["source_job_id"]
    assert created["snapshot"]["source_sku_id"] == "SKU-1"
    assert created["snapshot"]["slots"][0]["source_asset_id"]
    assert all(
        slot["source_url"].startswith("/api/v1/files/assets/")
        for slot in created["snapshot"]["slots"]
    )
    front = created["snapshot"]["slots"][0]["source_file_path"]
    assert storage.objects[front] == png("white")
    original_catalog_key = next(k for k in storage.objects if k.startswith("rag/products/"))
    storage.objects[original_catalog_key] = png("black")
    assert await post(client, ROOT, "create", payload, 201) == created
    await post(client, ROOT, "create", {**payload, "name": "changed"}, 409)
    await post(client, ROOT, "reviewer-create", payload, 403, role="reviewer")

    assert (await client.get(job, headers={"workspace": "other"})).status_code == 404
    assert (await client.get(ROOT, headers={"workspace": "other"})).json() == {"items": []}
    await post(client, f"{job}/colors/blue/trial", "foreign", expected=404, workspace="other")
    trial_result = await post(client, f"{job}/colors/blue/trial", "trial")
    (trial,) = trial_result["version_ids"]
    assert await post(client, f"{job}/colors/blue/trial", "trial") == trial_result
    await post(client, f"{job}/colors/red/trial", "trial", expected=409)
    await review(client, job, trial, "premature", expected=409)
    await runner.generate_version(store, UUID(trial))
    await runner.generate_version(store, UUID(trial))
    assert len(provider.calls) == 1
    assert provider.calls[0][1]["product_image_path"] == png("white")
    assert provider.calls[0][1]["color_reference_path"] == png("blue")
    await review(client, job, trial, "operator-denied", expected=403, role="operator")
    await review(client, job, trial, "bad", decision="revise")
    await post(client, f"{job}/generate", "blocked", {"color_ids": ["blue"]}, 409)
    (trial2,) = (
        await post(
            client,
            f"{job}/versions/{trial}/redo",
            "retry-trial",
            {
                "instruction": "adjust color",
            },
        )
    )["version_ids"]
    await runner.generate_version(store, UUID(trial2))
    await review(client, job, trial, "old-trial", expected=409)
    await review(client, job, trial2, "approved-trial")
    blocked = await post(client, f"{job}/generate", "all", {}, 409)
    assert blocked["detail"]["color_ids"] == ["red"]
    batch = await post(client, f"{job}/generate", "batch", {"color_ids": ["blue"]})
    first, second = batch["version_ids"]
    assert (await post(client, f"{job}/generate", "batch-2", {"color_ids": ["blue"]}))[
        "version_ids"
    ] == []
    await runner.generate_version(store, UUID(first))
    assert provider.calls[-1][1]["additional_product_images"] == (
        ("approved color trial", png("blue")),
    )
    provider.invalid = True
    await runner.generate_version(store, UUID(second))
    provider.invalid = False
    versions_by_id = {row["id"]: row for row in (await client.get(job)).json()["versions"]}
    assert versions_by_id[second]["status"] == "failed"
    assert versions_by_id[first]["trial_version_id"] == trial2
    assert versions_by_id[first]["quality_check"] == "manual_review_required"
    await review(client, job, first, "approve-first", final=True)
    export = {"color_ids": ["blue"]}
    assert (await client.post(f"{job}/export", json=export)).status_code == 409
    response = await client.post(f"{job}/export", json={**export, "allow_partial": True})
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["files"][0]["version_id"] == first
        assert manifest["missing"] == [
            {
                "color_id": "blue",
                "slot_id": "back",
                "color": "蓝色",
                "slot": "背面",
                "reason": "no_final",
            }
        ]
        assert archive.read(manifest["files"][0]["file"]) == png("blue")

    gallery = {"color_id": "blue", "target_product_id": "blue-target", "slot_ids": ["front"]}
    await post(
        client,
        f"{job}/library-import",
        "foreign-target",
        {**gallery, "target_product_id": "foreign-target"},
        404,
    )
    added = await post(client, f"{job}/library-import", "import", gallery, 200)
    assert await post(client, f"{job}/library-import", "import", gallery, 200) == added
    assert await post(client, f"{job}/library-import", "import-new", gallery, 200) == added
    async with store.engine.connect() as conn:
        gallery_urls = (
            await conn.execute(
                select(products.c.gallery_image_urls).where(
                    products.c.document_id == "blue-target",
                )
            )
        ).scalar_one()
        gallery_sources = (
            await conn.execute(
                select(products.c.gallery_image_sources).where(
                    products.c.document_id == "blue-target",
                )
            )
        ).scalar_one()
    assert gallery_urls == ["original-gallery", *added["urls"]]
    assert [source["source"] for source in gallery_sources] == ["recolor"]
    assert gallery_sources[0]["version_id"] == added["version_ids"][0]
    (redo,) = (await post(client, f"{job}/versions/{first}/redo", "redo-first", {}))["version_ids"]
    await runner.generate_version(store, UUID(redo))
    result = (await client.get(job)).json()["versions"]
    assert next(row for row in result if row["id"] == first)["is_final"]
    assert next(row for row in result if row["id"] == redo)["previous_version_id"] == first
    await review(client, job, redo, "new-final", final=True)
    result = (await client.get(job)).json()["versions"]
    assert not next(row for row in result if row["id"] == first)["is_final"]
    await post(client, f"{job}/versions/{trial2}/redo", "reopen-trial", {})
    assert (
        await client.post(f"{job}/export", json={"color_ids": ["blue"], "slot_ids": ["front"]})
    ).status_code == 409


@pytest.mark.asyncio
async def test_storage_input_scope_and_expired_worker(setup):
    client, store, storage, provider, payload = setup
    await post(client, ROOT, "cross-tenant-source", payload, 404, workspace="other")
    await post(
        client,
        ROOT,
        "forbidden-product-source",
        {**payload, "source_product_id": "blue-target"},
        422,
    )
    for photo in (
        "http://outside.test/a.png",
        f"/api/v1/files/uploads/{uuid4()}/a.png",
        "/api/v1/files/rag/products/global/another.png",
    ):
        colors = [{**payload["colors"][0], "reference_url": photo}]
        await post(client, ROOT, "foreign-image", {**payload, "colors": colors}, 422)
    assert storage.reads == []
    created = await post(client, ROOT, "create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (identifier,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    version_id = UUID(identifier)
    assert await store.recover_queue() == [version_id]
    assert await store.claim(version_id)
    async with store.engine.begin() as conn:
        await conn.execute(
            update(versions)
            .where(versions.c.id == version_id)
            .values(
                lease_until=tables.now_utc() - timedelta(seconds=1),
            )
        )
    assert await store.recover_queue() == []
    await store.finish(version_id, file_key="late.png")
    await runner.generate_version(store, version_id)
    (row,) = (await client.get(job)).json()["versions"]
    assert row["status"] == "failed" and row["file_url"] is None and not provider.calls


@pytest.mark.asyncio
async def test_only_successful_same_sku_generated_assets_can_be_base_images(setup):
    client, store, storage, provider, payload = setup
    async with store.engine.begin() as conn:
        mixed_sku_asset = uuid4()
        await conn.execute(
            assets.insert().values(
                asset_id=mixed_sku_asset,
                job_id=UUID(payload["source_job_id"]),
                tenant_id=UUID(
                    next(key.split("/")[1] for key in storage.objects if key.startswith("uploads/"))
                ),
                sku_id="SKU-OTHER",
                output_type="main_image",
                model_used="test",
                file_path="generated/other.png",
                status=tables.AssetStatus.success,
            )
        )
    mixed = {**payload, "slots": [*payload["slots"]]}
    mixed["slots"][1] = {**mixed["slots"][1], "source_asset_id": str(mixed_sku_asset)}
    await post(client, ROOT, "mixed-sku", mixed, 422)

    invalid_status = uuid4()
    async with store.engine.begin() as conn:
        await conn.execute(
            assets.insert().values(
                asset_id=invalid_status,
                job_id=UUID(payload["source_job_id"]),
                tenant_id=UUID(
                    next(key.split("/")[1] for key in storage.objects if key.startswith("uploads/"))
                ),
                sku_id="SKU-1",
                output_type="video",
                model_used="test",
                file_path="generated/video.mp4",
                status=tables.AssetStatus.success,
            )
        )
    invalid = {**payload, "slots": [*payload["slots"]]}
    invalid["slots"][0] = {**invalid["slots"][0], "source_asset_id": str(invalid_status)}
    await post(client, ROOT, "not-image", invalid, 422)

    failed_asset = uuid4()
    async with store.engine.begin() as conn:
        await conn.execute(
            assets.insert().values(
                asset_id=failed_asset,
                job_id=UUID(payload["source_job_id"]),
                tenant_id=UUID(
                    next(key.split("/")[1] for key in storage.objects if key.startswith("uploads/"))
                ),
                sku_id="SKU-1",
                output_type="main_image",
                model_used="test",
                file_path="generated/failed.png",
                status=tables.AssetStatus.failed,
            )
        )
    failed = {**payload, "slots": [*payload["slots"]]}
    failed["slots"][0] = {**failed["slots"][0], "source_asset_id": str(failed_asset)}
    await post(client, ROOT, "failed-asset", failed, 422)

    for forbidden in (
        {"source_url": "http://outside.test/image.png"},
        {"source_url": "/api/v1/files/rag/products/global/public.png"},
        {"source_url": "/api/v1/files/uploads/private/image.png"},
    ):
        old_contract = {
            **payload,
            "slots": [{**payload["slots"][0], **forbidden}, payload["slots"][1]],
        }
        await post(client, ROOT, f"url-base-{len(forbidden['source_url'])}", old_contract, 422)


@pytest.mark.asyncio
async def test_provider_reference_roles_are_recolor_specific():
    client = OpenRouterClient(api_key="test-only")
    standard = await client._image_payload("standard", "pro", product_image_path=png("white"))
    recolor = await client._image_payload(
        "recolor",
        "pro",
        product_image_path=png("white"),
        color_reference_path=png("blue"),
        additional_product_images=(("approved color trial", png("blue")),),
    )
    assert "construction, color, material" in standard["prompt"]
    assert "construction, color, material" not in recolor["prompt"]
    assert "Reference Image 3 is the TARGET COLOR SAMPLE" in recolor["prompt"]
    assert len(recolor["input_references"]) == 3


@pytest.mark.asyncio
async def test_target_color_photos_are_preserved_and_skip_generation(setup):
    client, store, storage, provider, payload = setup
    tenant_id = next(key.split("/")[1] for key in storage.objects if key.startswith("uploads/"))
    payload = {
        **payload,
        "colors": [
            {
                **payload["colors"][0],
                "slot_photos": {"back": runner.workspace_file_url(f"uploads/{tenant_id}/back.png")},
            }
        ],
    }
    created = await post(client, ROOT, "photo-create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    detail = (await client.get(job)).json()
    preserved = next(row for row in detail["versions"] if row["kind"] == "photo")
    assert preserved["slot_id"] == "back" and preserved["is_final"]
    preserved_key = preserved["file_url"].removeprefix("/api/v1/files/")
    assert preserved_key.startswith(f"assets/{tenant_id}/{created['id']}/inputs/")
    assert storage.objects[preserved_key] == png("gray")

    (trial,) = (await post(client, f"{job}/colors/blue/trial", "photo-trial"))["version_ids"]
    await runner.generate_version(store, UUID(trial))
    await review(client, job, trial, "photo-trial-approved")
    batch = await post(client, f"{job}/generate", "photo-batch", {"color_ids": ["blue"]})
    assert len(batch["version_ids"]) == 1
    await runner.generate_version(store, UUID(batch["version_ids"][0]))
    image = next(
        row for row in (await client.get(job)).json()["versions"] if row["kind"] == "image"
    )
    await review(client, job, image["id"], "photo-image-final", final=True)
    response = await client.post(f"{job}/export", json={"color_ids": ["blue"]})
    assert response.status_code == 200
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_gallery_lists_only_workspace_generated_image_assets_and_sku_siblings(setup):
    client, store, storage, provider, payload = setup
    response = await client.get("/api/v1/gallery")
    assert response.status_code == 200, response.text
    page = response.json()
    assert len(page["items"]) == 2
    assert {item["kind"] for item in page["items"]} == {"generated"}
    assert all(item["sku_id"] == "SKU-1" for item in page["items"])
    assert all(
        item["review_status"] is None and item["is_final"] is False for item in page["items"]
    )
    assert page["has_more"] is False

    source_job_id = payload["source_job_id"]
    siblings = await client.get(f"/api/v1/gallery/jobs/{source_job_id}", params={"sku_id": "SKU-1"})
    assert siblings.status_code == 200, siblings.text
    assert {item["id"] for item in siblings.json()["items"]} == {
        item["id"] for item in page["items"]
    }

    foreign = await client.get(
        f"/api/v1/gallery/jobs/{source_job_id}",
        params={"sku_id": "SKU-1"},
        headers={"workspace": "other"},
    )
    assert foreign.status_code == 200 and foreign.json()["items"] == []
    filtered = await client.get("/api/v1/gallery", params={"q": "not-a-sku"})
    assert filtered.status_code == 200 and filtered.json()["items"] == []

    created = await post(client, ROOT, "gallery-recolor", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (trial,) = (await post(client, f"{job}/colors/blue/trial", "gallery-trial"))["version_ids"]
    await runner.generate_version(store, UUID(trial))
    recolor_gallery = await client.get("/api/v1/gallery", params={"kind": "recolor"})
    assert recolor_gallery.status_code == 200, recolor_gallery.text
    [item] = recolor_gallery.json()["items"]
    assert item["kind"] == "recolor"
    assert item["color_name"] == "蓝色"
    assert item["output_type"] == "复色试色 · 正面"


def test_job_view_restores_source_url_for_existing_source_asset_snapshot():
    from mediaforge.gateway.routers.recolor import _job_view

    row = {
        "id": uuid4(),
        "created_by": uuid4(),
        "created_at": None,
        "snapshot": {
            "slots": [{"id": "front", "source_file_path": "assets/tenant/job/source.png"}]
        },
    }
    view = _job_view(row)
    assert (
        view["snapshot"]["slots"][0]["source_url"] == "/api/v1/files/assets/tenant/job/source.png"
    )

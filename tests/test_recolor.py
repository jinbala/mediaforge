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

from mediaforge.db import recolor_store, tables
from mediaforge.db.recolor_store import (
    RecolorStore,
    assets,
    operations,
    products,
    request_hash,
    versions,
)
from mediaforge.gateway import dependencies
from mediaforge.gateway.routers import gallery as gallery_api
from mediaforge.gateway.routers import recolor as api
from mediaforge.models.recolor import RecolorCreate
from mediaforge.models.tenant import Tenant, TenantPlan
from mediaforge.models.user import User
from mediaforge.orchestrator import recolor as runner
from mediaforge.workers.openrouter_client import OpenRouterClient

ROOT = "/api/v1/recolor/jobs"


def png(color, size=(6, 8), *, compress_level=-1):
    data = BytesIO()
    Image.new("RGB", size, color).save(data, "PNG", compress_level=compress_level)
    return data.getvalue()


class Storage:
    public_base_url = ""
    endpoint_url = "http://localhost:9000"
    bucket = "mediaforge"

    def __init__(self):
        self.objects = {}
        self.reads = []
        self.comparison_reads = []

    async def get_internal(self, key, *, max_bytes=None):
        (self.reads if max_bytes is None else self.comparison_reads).append(key)
        data = self.objects.get(key)
        if data is not None and max_bytes is not None and len(data) > max_bytes:
            raise ValueError("Object exceeds size limit")
        return data

    async def put_internal(self, key, data, content_type):
        self.objects[key] = data


class Provider:
    def __init__(self):
        self.calls = []
        self.invalid = False
        self.output = None

    def model_name(self, alias):
        return f"test/{alias}"

    async def generate_image(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if self.invalid:
            return b"invalid"
        if self.output is not None:
            return self.output
        width, height = map(int, kwargs["aspect_ratio"].split(":"))
        with Image.open(BytesIO(kwargs["product_image_path"])) as source:
            red, green, blue = source.convert("RGB").getpixel((0, 0))
        return png((255 - red, 255 - green, blue), (width * 6, height * 6))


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
        f"uploads/{tenant}/blue.png": png("navy"),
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
    monkeypatch.setattr(recolor_store, "get_storage", lambda: storage)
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


def assert_recolor_inputs(call, source_color, reference_color):
    _, kwargs = call
    assert kwargs["product_image_path"] == png(source_color)
    assert kwargs["color_reference_path"] == png(reference_color)
    assert "additional_product_images" not in kwargs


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
    trial_row = next(row for row in rows if row["id"] == trial)
    trial_key = trial_row["file_url"].removeprefix("/api/v1/files/")
    del storage.objects[trial_key]
    read_count = len(storage.reads)
    source_colors = {"side": "pink", "back": "gray", "detail": "purple"}
    for identifier, row in images.items():
        assert row["status"] == "queued" and row["trial_version_id"] == trial
        await runner.generate_version(store, UUID(identifier))
        assert_recolor_inputs(provider.calls[-1], source_colors[row["slot_id"]], "navy")
    assert len(provider.calls) == 4
    assert trial_key not in storage.reads[read_count:]
    assert trial_key in storage.comparison_reads
    assert_recolor_inputs(provider.calls[0], "white", "navy")
    finished = {
        row["id"]: row["status"]
        for row in (await client.get(job)).json()["versions"]
        if row["id"] in images
    }
    assert finished == dict.fromkeys(images, "ready")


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
    client, store, _, provider, payload = setup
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

    (third,) = (await post(client, f"{job}/versions/{second}/redo", "supersede-before-worker", {}))[
        "version_ids"
    ]
    await runner.generate_version(store, UUID(third))
    await review(client, job, third, "new-current-approved")
    await runner.generate_version(store, UUID(identifier))
    rows = (await client.get(job)).json()["versions"]
    assert next(row for row in rows if row["id"] == identifier)["status"] == "failed"
    assert len(provider.calls) == 3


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
    assert_recolor_inputs(provider.calls[0], "white", "navy")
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
    assert_recolor_inputs(provider.calls[-1], "white", "navy")
    provider.invalid = True
    await runner.generate_version(store, UUID(second))
    provider.invalid = False
    versions_by_id = {row["id"]: row for row in (await client.get(job)).json()["versions"]}
    assert versions_by_id[second]["status"] == "failed"
    assert versions_by_id[first]["trial_version_id"] == trial2
    assert versions_by_id[first]["quality_check"] == "manual_review_required"
    gallery_response = await client.get("/api/v1/gallery", params={"job_id": created["id"]})
    assert gallery_response.status_code == 200, gallery_response.text
    assert {row["id"] for row in gallery_response.json()["items"]} == {trial, trial2, first}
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
        assert archive.read(manifest["files"][0]["file"]) == png("blue", (6, 6))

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
        legacy_hash = await conn.scalar(
            select(operations.c.request_hash).where(
                operations.c.job_id == UUID(created["id"]), operations.c.key == "import"
            )
        )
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
    assert legacy_hash == request_hash({"action": "import", "subject": None, "payload": gallery})
    assert gallery_urls == ["original-gallery", *added["urls"]]
    assert [source["source"] for source in gallery_sources] == ["recolor"]
    assert gallery_sources[0]["version_id"] == added["version_ids"][0]
    (redo,) = (await post(client, f"{job}/versions/{first}/redo", "redo-first", {}))["version_ids"]
    await runner.generate_version(store, UUID(redo))
    assert_recolor_inputs(provider.calls[-1], "white", "navy")
    result = (await client.get(job)).json()["versions"]
    assert next(row for row in result if row["id"] == first)["is_final"]
    redone = next(row for row in result if row["id"] == redo)
    assert redone["previous_version_id"] == first
    assert redone["trial_version_id"] == trial2
    await review(client, job, redo, "new-final", final=True)
    result = (await client.get(job)).json()["versions"]
    assert not next(row for row in result if row["id"] == first)["is_final"]
    await post(client, f"{job}/versions/{trial2}/redo", "reopen-trial", {})
    assert (
        await client.post(f"{job}/export", json={"color_ids": ["blue"], "slot_ids": ["front"]})
    ).status_code == 409


@pytest_asyncio.fixture
async def same_slot_versions(setup):
    client, store, storage, provider, payload = setup
    created = await post(client, ROOT, "create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (trial_v1,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    await runner.generate_version(store, UUID(trial_v1))
    (trial_v2,) = (await post(client, f"{job}/versions/{trial_v1}/redo", "redo", {}))["version_ids"]
    await runner.generate_version(store, UUID(trial_v2))
    await review(client, job, trial_v2, "approve-trial")
    selection = {"color_ids": ["blue"], "slot_ids": ["front"]}
    (image_v1,) = (await post(client, f"{job}/generate", "batch", selection))["version_ids"]
    provider.output = png("royalblue", (6, 6))
    await runner.generate_version(store, UUID(image_v1))
    provider.output = None
    await review(client, job, image_v1, "approve-image")

    response = await client.get(job)
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["delivery_version_ids"] == []
    rows = {row["id"]: row for row in detail["versions"]}
    assert (rows[trial_v2]["kind"], rows[trial_v2]["version"]) == ("trial", 2)
    assert (rows[image_v1]["kind"], rows[image_v1]["version"]) == ("image", 1)
    assert rows[image_v1]["trial_version_id"] == trial_v2
    assert {(row["color_id"], row["slot_id"]) for row in rows.values()} == {("blue", "front")}
    return client, store, storage, job, rows[trial_v2], rows[image_v1]


async def assert_front_delivery(client, store, storage, job, picked, key):
    response = await client.get(job)
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["delivery_version_ids"] == [picked["id"]]

    response = await client.post(
        f"{job}/export", json={"color_ids": ["blue"], "slot_ids": ["front"]}
    )
    assert response.status_code == 200, response.text
    file_key = picked["file_url"].removeprefix("/api/v1/files/")
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["missing"] == []
        (exported,) = manifest["files"]
        assert exported["version_id"] == picked["id"]
        assert archive.read(exported["file"]) == storage.objects[file_key]

    imported = await post(
        client,
        f"{job}/library-import",
        key,
        {"color_id": "blue", "target_product_id": "blue-target", "slot_ids": ["front"]},
        200,
    )
    assert imported["version_ids"] == [picked["id"]]
    assert imported["urls"] == [picked["file_url"]]
    async with store.engine.connect() as conn:
        gallery_urls, gallery_sources = (
            await conn.execute(
                select(products.c.gallery_image_urls, products.c.gallery_image_sources).where(
                    products.c.document_id == "blue-target"
                )
            )
        ).one()
    assert picked["file_url"] in gallery_urls
    assert [
        source["version_id"] for source in gallery_sources if source["url"] == picked["file_url"]
    ] == [picked["id"]]
    return detail


@pytest.mark.asyncio
async def test_final_delivery_switches_between_trial_v2_and_image_v1(same_slot_versions):
    client, store, storage, job, trial, image = same_slot_versions
    for step, picked in enumerate((trial, image, trial), start=1):
        await review(client, job, picked["id"], f"final-{step}", final=True)
        detail = await assert_front_delivery(client, store, storage, job, picked, f"import-{step}")
        assert detail["approved_trials"]["blue"] == trial["id"]
        assert [row["id"] for row in detail["versions"] if row["is_final"]] == [picked["id"]]


@pytest.mark.asyncio
async def test_delivery_rejects_replaced_finals_but_replays_completed_import(same_slot_versions):
    client, store, storage, job, trial, image = same_slot_versions
    await review(client, job, trial["id"], "final-trial", final=True)
    expected = (await client.get(job)).json()["delivery_version_ids"]
    export = {"color_ids": ["blue"], "slot_ids": ["front"], "expected_version_ids": expected}
    delivery = {
        "color_id": "blue",
        "slot_ids": ["front"],
        "target_product_id": "blue-target",
        "expected_version_ids": expected,
    }
    route = f"{job}/library-import"
    original = await post(client, route, "import-trial", delivery, 200)
    assert original["version_ids"] == [trial["id"]]

    await review(client, job, image["id"], "replace-final", final=True)
    del storage.objects[trial["file_url"].removeprefix("/api/v1/files/")]
    storage.reads.clear()
    assert await post(client, route, "import-trial", delivery, 200) == original
    changed = {**delivery, "expected_version_ids": [image["id"]]}
    assert (await post(client, route, "import-trial", changed, 409))["detail"] == (
        "此幂等键已用于不同请求"
    )
    stale = (await post(client, route, "stale-import", delivery, 409))["detail"]
    assert stale["code"] == "recolor_selection_changed" and "刷新" in stale["msg"]
    for version_ids in (expected, [], [*expected, image["id"]]):
        response = await client.post(
            f"{job}/export",
            json={**export, "expected_version_ids": version_ids, "allow_partial": True},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == stale
    response = await client.post(
        f"{job}/export", json={**export, "expected_version_ids": expected * 2}
    )
    assert response.status_code == 422, response.text
    assert storage.reads == []
    async with store.engine.connect() as conn:
        urls = await conn.scalar(
            select(products.c.gallery_image_urls).where(products.c.document_id == "blue-target")
        )
    assert urls == ["original-gallery", trial["file_url"]]


@pytest.mark.asyncio
async def test_missing_final_objects_require_partial_export_and_prevent_any_import_write(
    same_slot_versions,
):
    client, store, storage, job, trial, image = same_slot_versions
    await review(client, job, trial["id"], "final-front", final=True)
    (back,) = (
        await post(
            client, f"{job}/generate", "fill-back", {"color_ids": ["blue"], "slot_ids": ["back"]}
        )
    )["version_ids"]
    await runner.generate_version(store, UUID(back))
    await review(client, job, back, "final-back", final=True)
    detail = (await client.get(job)).json()
    expected = detail["delivery_version_ids"]
    assert expected == [trial["id"], back]
    back_url = next(row["file_url"] for row in detail["versions"] if row["id"] == back)
    back_key = back_url.removeprefix("/api/v1/files/")
    front_key = trial["file_url"].removeprefix("/api/v1/files/")
    back_data = storage.objects.pop(back_key)

    export = {
        "color_ids": ["blue"],
        "slot_ids": ["front", "back"],
        "expected_version_ids": expected,
    }
    response = await client.post(f"{job}/export", json=export)
    assert response.status_code == 409, response.text
    error = response.json()["detail"]
    assert error["code"] == "recolor_partial_available" and "背面" in error["msg"]
    assert [(row["slot_id"], row["version_id"], row["reason"]) for row in error["missing"]] == [
        ("back", back, "file_missing"),
    ]
    partial_export = {**export, "allow_partial": True}
    response = await client.post(f"{job}/export", json=partial_export)
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        (file,) = manifest["files"]
        assert file["version_id"] == trial["id"]
        assert archive.read(file["file"]) == storage.objects[front_key]
        assert manifest["missing"] == error["missing"]

    delivery = {
        "color_id": "blue",
        "slot_ids": export["slot_ids"],
        "target_product_id": "blue-target",
        "expected_version_ids": expected,
    }
    route = f"{job}/library-import"
    job_id = UUID(detail["id"])
    audit = tables.AuditLogTable.__table__
    product = select(products).where(products.c.document_id == "blue-target")
    async with store.engine.connect() as conn:
        before = (await conn.execute(product)).mappings().one()
    one_missing = (await post(client, route, "import-full", delivery, 409))["detail"]
    assert [row["slot_id"] for row in one_missing["missing"]] == ["back"]

    front_data = storage.objects.pop(front_key)
    response = await client.post(f"{job}/export", json=export)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "recolor_files_missing"
    error = (await post(client, route, "import-full", delivery, 409))["detail"]
    assert error["code"] == "recolor_files_missing"
    assert "正面" in error["msg"] and "背面" in error["msg"]
    assert error["missing"] == [
        {
            "color_id": "blue",
            "slot_id": slot,
            "color": "蓝色",
            "slot": name,
            "version_id": version,
            "reason": "file_missing",
        }
        for slot, name, version in (("front", "正面", trial["id"]), ("back", "背面", back))
    ]
    async with store.engine.connect() as conn:
        assert (await conn.execute(product)).mappings().one() == before
        assert await conn.scalar(
            select(operations.c.key).where(
                operations.c.job_id == job_id, operations.c.key == "import-full"
            )
        ) is None
        assert await conn.scalar(
            select(audit.c.action).where(
                audit.c.tenant_id == before["tenant_id"], audit.c.action == "recolor_import"
            )
        ) is None

    storage.objects.update({front_key: front_data, back_key: back_data})
    imported = await post(client, route, "import-full", delivery, 200)
    assert imported["version_ids"] == expected
    assert imported["urls"] == [trial["file_url"], back_url]
    assert await post(
        client,
        route,
        "import-full",
        {**delivery, "expected_version_ids": list(reversed(expected))},
        200,
    ) == imported

    await review(client, job, image["id"], "replace-front", final=True)
    response = await client.post(f"{job}/export", json=partial_export)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "recolor_selection_changed"


@pytest.mark.asyncio
@pytest.mark.parametrize("newest_kind", ["trial", "image"])
async def test_legacy_duplicate_finals_prefer_latest_review(same_slot_versions, newest_kind):
    client, store, storage, job, trial, image = same_slot_versions
    newest, older = (trial, image) if newest_kind == "trial" else (image, trial)
    now = tables.now_utc()
    newer_review = now + timedelta(seconds=1)
    later_update = now + timedelta(seconds=2)
    async with store.engine.begin() as conn:
        for row, reviewed_at, updated_at in (
            (older, now, later_update),
            (newest, newer_review, newer_review),
        ):
            await conn.execute(
                update(versions)
                .where(versions.c.id == UUID(row["id"]))
                .values(
                    is_final=True,
                    review={**row["review"], "final": True, "reviewed_at": reviewed_at.isoformat()},
                    updated_at=updated_at,
                )
            )

    await assert_front_delivery(client, store, storage, job, newest, "import-legacy")


@pytest.mark.asyncio
@pytest.mark.parametrize("collision_kind", ["trial", "image"])
async def test_same_color_duplicate_pixels_fail_across_slots_but_not_on_redo(setup, collision_kind):
    client, store, storage, provider, payload = setup
    created = await post(client, ROOT, "create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (trial,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    await runner.generate_version(store, UUID(trial))
    await review(client, job, trial, "approve-trial")
    front, back = (await post(client, f"{job}/generate", "batch", {"color_ids": ["blue"]}))[
        "version_ids"
    ]
    provider.output = png("royalblue", (6, 6))
    await runner.generate_version(store, UUID(front))
    rows = {row["id"]: row for row in (await client.get(job)).json()["versions"]}
    assert rows[front]["slot_id"] == "front" and rows[front]["status"] == "ready"
    front_key = rows[front]["file_url"].removeprefix("/api/v1/files/")
    assert storage.objects[front_key] == png("royalblue", (6, 6))

    collision_id, color = (trial, "blue") if collision_kind == "trial" else (front, "royalblue")
    collision_key = rows[collision_id]["file_url"].removeprefix("/api/v1/files/")
    provider.output = png(color, (6, 6), compress_level=0)
    assert storage.objects[collision_key] == png(color, (6, 6))
    assert provider.output != storage.objects[collision_key]
    output_keys = set(storage.objects)
    await runner.generate_version(store, UUID(back))
    rows = {row["id"]: row for row in (await client.get(job)).json()["versions"]}
    assert rows[back]["slot_id"] == "back" and rows[back]["status"] == "failed"
    assert rows[back]["file_url"] is None and rows[back]["error"]
    assert set(storage.objects) == output_keys
    assert_recolor_inputs(provider.calls[-1], "gray", "navy")

    (redo,) = (await post(client, f"{job}/versions/{front}/redo", "redo-front", {}))["version_ids"]
    provider.output = png("royalblue", (6, 6), compress_level=0)
    await runner.generate_version(store, UUID(redo))
    rows = {row["id"]: row for row in (await client.get(job)).json()["versions"]}
    assert rows[redo]["previous_version_id"] == front and rows[redo]["status"] == "ready"
    redo_key = rows[redo]["file_url"].removeprefix("/api/v1/files/")
    assert storage.objects[redo_key] == storage.objects[front_key]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "expected_status"),
    [
        pytest.param((1024, 1360), "ready", id="openai-3x4"),
        pytest.param((756, 1000), "ready", id="inside-relative-1-percent"),
        pytest.param((759, 1000), "failed", id="outside-relative-1-percent"),
    ],
)
async def test_generated_output_requires_requested_aspect_ratio(setup, size, expected_status):
    client, store, _, provider, payload = setup
    front, back = payload["slots"]
    payload = {**payload, "slots": [{**front, "aspect_ratio": "3:4"}, back]}
    created = await post(client, ROOT, "create", payload, 201)
    job = f"{ROOT}/{created['id']}"
    (trial,) = (await post(client, f"{job}/colors/blue/trial", "trial"))["version_ids"]
    provider.output = png("blue", size)
    await runner.generate_version(store, UUID(trial))
    (row,) = (await client.get(job)).json()["versions"]
    assert [kwargs["aspect_ratio"] for _, kwargs in provider.calls] == ["3:4"]
    assert row["id"] == trial and row["status"] == expected_status
    if expected_status == "ready":
        assert row["file_url"] and row["error"] is None
    else:
        assert row["file_url"] is None and row["error"]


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
    standard = await client._image_payload(
        "standard",
        "pro",
        product_image_path=png("white"),
        additional_product_images=(("detail", png("gray")),),
    )
    recolor = await client._image_payload(
        "recolor",
        "pro",
        product_image_path=png("white"),
        color_reference_path=png("navy"),
    )
    assert "construction, color, material" in standard["prompt"]
    assert "Reference Image 2 is a supplemental detail photograph" in standard["prompt"]
    assert len(standard["input_references"]) == 2
    assert "construction, color, material" not in recolor["prompt"]
    assert "Reference Image 1 is the authoritative SOURCE PRODUCT IMAGE" in recolor["prompt"]
    assert "Reference Image 2 is the TARGET COLOR SAMPLE" in recolor["prompt"]
    assert "Use only its color" in recolor["prompt"]
    assert len(recolor["input_references"]) == 2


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
    assert detail["delivery_version_ids"] == [preserved["id"]]

    photo = preserved["id"]
    await post(client, f"{job}/versions/{photo}/redo", "photo-redo", {}, 409)
    await review(client, job, photo, "photo-revise", decision="revise", expected=409)
    await review(client, job, photo, "photo-final", final=True, expected=409)
    assert (await client.get(job)).json()["versions"] == [preserved]
    assert not provider.calls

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
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        by_slot = {entry["slot_id"]: entry for entry in manifest["files"]}
        assert by_slot["front"]["version_id"] == image["id"]
        assert by_slot["back"]["version_id"] == photo
        assert archive.read(by_slot["back"]["file"]) == png("gray")
    assert len(provider.calls) == 2

    legacy_photo = uuid4()
    async with store.engine.begin() as conn:
        await conn.execute(
            versions.insert().values(
                id=legacy_photo,
                job_id=UUID(created["id"]),
                kind="photo",
                color_id="blue",
                slot_id="back",
                version=2,
                requested_by=UUID(created["created_by"]),
                previous_version_id=UUID(photo),
                status="queued",
            )
        )
    await runner.generate_version(store, legacy_photo)
    detail = (await client.get(job)).json()
    rows = {row["id"]: row for row in detail["versions"]}
    assert rows[str(legacy_photo)]["status"] == "failed"
    assert rows[str(legacy_photo)]["file_url"] is None
    assert rows[photo] == preserved
    assert set(detail["delivery_version_ids"]) == {image["id"], photo}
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


@pytest.mark.asyncio
async def test_gallery_job_filter_shows_both_ready_colors_before_final_review(setup):
    client, store, storage, provider, payload = setup
    job_id = (await post(client, ROOT, "target-job", payload, 201))["id"]
    other_job_id = (await post(client, ROOT, "same-sku-job", payload, 201))["id"]
    job, other_job = (f"{ROOT}/{identifier}" for identifier in (job_id, other_job_id))
    (other_trial,) = (await post(client, f"{other_job}/colors/blue/trial", "other-trial"))[
        "version_ids"
    ]
    await runner.generate_version(store, UUID(other_trial))

    async def gallery_page(*, headers=None, **params):
        response = await client.get(
            "/api/v1/gallery", params={"job_id": job_id, **params}, headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        return response.json()

    trials = set()
    for color in ("blue", "red"):
        (trial,) = (await post(client, f"{job}/colors/{color}/trial", f"{color}-trial"))[
            "version_ids"
        ]
        await runner.generate_version(store, UUID(trial))
        await review(client, job, trial, f"{color}-approved")
        trials.add(trial)

    batch = await post(client, f"{job}/generate", "both-colors", {"slot_ids": ["back"]})
    detail = (await client.get(job)).json()
    images = {row["color_id"]: row["id"] for row in detail["versions"] if row["kind"] == "image"}
    assert set(images) == {"blue", "red"}
    assert set(images.values()) == set(batch["version_ids"])
    async with store.engine.begin() as conn:
        await conn.execute(
            update(versions)
            .where(versions.c.id == UUID(images["blue"]))
            .values(file_key="stale-output.png")
        )
    assert {row["id"] for row in (await gallery_page())["items"]} == trials

    output = {"blue": png("royalblue", (6, 6)), "red": png("crimson", (6, 6))}
    for color, identifier in images.items():
        provider.output = output[color]
        await runner.generate_version(store, UUID(identifier))

    page = await gallery_page(q=" sku-1 ")
    assert page["has_more"] is False
    by_id = {row["id"]: row for row in page["items"]}
    assert set(by_id) == trials | set(images.values())
    assert all(row["job_id"] == job_id and row["kind"] == "recolor" for row in by_id.values())
    for color, label in (("blue", "蓝色"), ("red", "红色")):
        row = by_id[images[color]]
        assert row["color_name"] == label
        assert row["output_type"] == "复色生成 · 背面"
        assert row["is_final"] is False
        assert storage.objects[row["file_url"].removeprefix("/api/v1/files/")] == output[color]

    other_page = await gallery_page(job_id=other_job_id, limit=1)
    assert [row["id"] for row in other_page["items"]] == [other_trial]
    assert other_page["has_more"] is False
    assert [row["id"] for row in (await gallery_page(q="image:red"))["items"]] == [images["red"]]
    assert await gallery_page(q="not-a-sku") == {"items": [], "has_more": False}
    assert await gallery_page(headers={"workspace": "other"}) == {"items": [], "has_more": False}
    invalid = await client.get("/api/v1/gallery", params={"job_id": job_id[:8]})
    assert invalid.status_code == 422

    async with store.engine.begin() as conn:
        await conn.execute(
            update(versions).where(versions.c.id == UUID(images["blue"])).values(file_key=None)
        )
    assert {row["id"] for row in (await gallery_page())["items"]} == trials | {images["red"]}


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

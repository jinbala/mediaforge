from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from sqlalchemy import select

from mediaforge.db import gallery_template_store, tables
from mediaforge.db.recolor_store import RecolorError, RecolorStore
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.gateway.routers import gallery
from mediaforge.models.gallery_template import TemplateBatchProduct
from mediaforge.models.tenant import Tenant, TenantPlan

ROOT = "/api/v1/gallery"
TRASH = f"{ROOT}/trash"
RESTORE = f"{TRASH}/restore"
FOLDERS = f"{ROOT}/folders"
MOVE = f"{FOLDERS}/items"
WORKSPACE = Tenant(tenant_id=uuid4(), name="Gallery workspace", plan=TenantPlan.pro)
OTHER_WORKSPACE = Tenant(tenant_id=uuid4(), name="Other workspace", plan=TenantPlan.pro)
OTHER = {"workspace": "other"}
JOB, FOREIGN_JOB, RECOLOR_JOB = uuid4(), uuid4(), uuid4()
SHARED_ID, UNFILED_ID, FAILED_ID, FOREIGN_ID = (uuid4() for _ in range(4))
SKU = "GEN-A"


def _item(kind, image_id):
    return {"kind": kind, "id": str(image_id)}


async def _list(client, *, headers=None, **params):
    response = await client.get(ROOT, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return {(row["kind"], row["id"]): row for row in response.json()["items"]}


async def _folder(client, name):
    response = await client.post(FOLDERS, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _change(client, path, items, changed, **kwargs):
    response = await client.put(path, json={"items": items}, **kwargs)
    assert response.status_code == 200, response.text
    assert response.json() == {"changed": changed}


@pytest_asyncio.fixture
async def client(db_engine):
    tenant_id, foreign_tenant_id = WORKSPACE.tenant_id, OTHER_WORKSPACE.tenant_id
    source = {
        "image_model": "fast",
        "skus": [{"sku_id": SKU, "target_platforms": ["amazon"], "output_types": ["main_image"]}],
    }
    async with db_engine.begin() as conn:
        await conn.execute(
            tables.TenantTable.__table__.insert(),
            [
                {"tenant_id": tenant.tenant_id, "name": tenant.name, "api_key_hash": "test"}
                for tenant in (WORKSPACE, OTHER_WORKSPACE)
            ],
        )
        await conn.execute(
            tables.JobTable.__table__.insert(),
            [
                {"job_id": job, "tenant_id": owner, "total_skus": 1, "input_data": source}
                for job, owner in ((JOB, tenant_id), (FOREIGN_JOB, foreign_tenant_id))
            ],
        )
        await conn.execute(
            tables.AssetTable.__table__.insert(),
            [
                {
                    "asset_id": image_id,
                    "tenant_id": owner,
                    "job_id": job,
                    "sku_id": SKU,
                    "output_type": "main_image",
                    "platform": "amazon",
                    "file_path": f"/generated/{image_id}.png",
                    "model_used": "test-model",
                    "status": status,
                }
                for image_id, owner, job, status in (
                    (SHARED_ID, tenant_id, JOB, tables.AssetStatus.success),
                    (UNFILED_ID, tenant_id, JOB, tables.AssetStatus.success),
                    (FAILED_ID, tenant_id, JOB, tables.AssetStatus.failed),
                    (FOREIGN_ID, foreign_tenant_id, FOREIGN_JOB, tables.AssetStatus.success),
                )
            ],
        )
        await conn.execute(
            tables.AssetReviewTable.__table__.insert().values(
                asset_id=SHARED_ID, decision="approved", reviewer_id=uuid4(), final=True
            )
        )
        await conn.execute(
            tables.RecolorJobTable.__table__.insert().values(
                id=RECOLOR_JOB,
                tenant_id=tenant_id,
                created_by=uuid4(),
                submission_key="test",
                request_hash="test",
                snapshot={
                    "source_sku_id": "REC-B",
                    "colors": [{"id": "blue", "name": "Blue"}],
                    "slots": [{"id": "front", "name": "Front"}],
                },
            )
        )
        await conn.execute(
            tables.RecolorVersionTable.__table__.insert().values(
                id=SHARED_ID,
                job_id=RECOLOR_JOB,
                kind="image",
                color_id="blue",
                slot_id="front",
                version=1,
                requested_by=uuid4(),
                status="ready",
                file_key="recolors/blue-front.png",
                review={"decision": "approved"},
                is_final=True,
            )
        )

    async def workspace(request: Request) -> Tenant:
        return OTHER_WORKSPACE if request.headers.get("workspace") == "other" else WORKSPACE

    app = FastAPI()
    app.include_router(gallery.router)
    app.dependency_overrides[get_tenant_only] = workspace
    app.dependency_overrides[gallery.get_gallery_engine] = lambda: db_engine
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def test_trash_preserves_membership_and_review_until_restore(client, db_engine):
    original = await _folder(client, "Original")
    destination = await _folder(client, "Destination")
    generated, recolor = (_item(kind, SHARED_ID) for kind in ("generated", "recolor"))
    generated_key, recolor_key = ((kind, str(SHARED_ID)) for kind in ("generated", "recolor"))
    unfiled = _item("generated", UNFILED_ID)

    move = await client.put(MOVE, json={"folder_id": original, "items": [generated, recolor]})
    assert move.status_code == 200 and move.json() == {"moved": 2}
    active_original = await _list(client, folder=original)
    assert active_original[generated_key]["is_final"] is True
    assert active_original[generated_key]["review_status"] == "approved"
    assert active_original[generated_key]["template_eligible"] is True
    assert set(await _list(client, folder=original, job_id=str(RECOLOR_JOB))) == {recolor_key}
    assert not await _list(client, folder="unfiled", job_id=str(RECOLOR_JOB))

    await _change(client, TRASH, [generated] * 101, 1)
    first_trash = await _list(client, folder="trash")
    assert set(first_trash) == {generated_key}
    assert first_trash[generated_key]["folder_id"] == original
    assert first_trash[generated_key]["is_final"] is True
    assert first_trash[generated_key]["template_eligible"] is False
    assert datetime.fromisoformat(first_trash[generated_key]["deleted_at"])
    assert set(await _list(client, folder=original)) == {recolor_key}
    await _change(client, TRASH, [generated], 0)
    assert await _list(client, folder="trash") == first_trash

    await _change(client, TRASH, [generated, recolor], 1)
    assert set(await _list(client, folder="trash")) == {generated_key, recolor_key}
    assert set(await _list(client, folder="trash", kind="recolor", q="REC-B")) == {recolor_key}
    assert set(await _list(client, folder="trash", job_id=str(JOB))) == {generated_key}
    assert not await _list(client, folder="all", job_id=str(RECOLOR_JOB))
    for params in ({}, {"folder": "all"}, {"folder": "unfiled"}):
        assert set(await _list(client, **params)) == {("generated", str(UNFILED_ID))}
    assert not await _list(client, folder=original)
    for folder_id in (destination, None):
        response = await client.put(
            MOVE, json={"folder_id": folder_id, "items": [unfiled, recolor]}
        )
        assert response.status_code == 404
    assert not await _list(client, folder=destination)

    await _change(client, RESTORE, [generated, generated], 1)
    await _change(client, RESTORE, [generated], 0)
    assert await _list(client, folder=original) == {generated_key: active_original[generated_key]}

    style_jobs = tables.StyleUnifyJobTable.__table__
    style_ids = [uuid4(), uuid4()]
    now = datetime.now(UTC)
    async with db_engine.begin() as conn:
        await conn.execute(
            style_jobs.insert(),
            [
                {
                    "id": job_id,
                    "tenant_id": WORKSPACE.tenant_id,
                    "created_by": uuid4(),
                    "idempotency_key": str(job_id),
                    "request_digest": "test",
                    "snapshot": {},
                    "state": {},
                    "active": True,
                    "created_at": now,
                    "updated_at": now,
                    "gallery_folder_id": UUID(folder_id),
                }
                for job_id, folder_id in zip(style_ids, [original, destination], strict=True)
            ],
        )
    assert (await client.delete(f"{FOLDERS}/{original}")).status_code == 204
    async with db_engine.connect() as conn:
        associated = await conn.execute(select(style_jobs.c.id, style_jobs.c.gallery_folder_id))
        assert {row.id: row.gallery_folder_id for row in associated} == {
            style_ids[0]: None, style_ids[1]: UUID(destination),
        }
    assert (await _list(client, folder="trash"))[recolor_key]["folder_id"] is None
    await _change(client, RESTORE, [recolor], 1)
    assert not await _list(client, folder="trash")
    assert (await _list(client, folder="unfiled"))[recolor_key] == {
        **active_original[recolor_key], "folder_id": None,
    }
    await _change(client, TRASH, [generated, recolor], 2)
    await _change(client, RESTORE, [generated, recolor], 2)


async def test_trash_mutations_are_atomic_and_workspace_scoped(client):
    local = _item("generated", SHARED_ID)
    foreign = _item("generated", FOREIGN_ID)
    for invalid in (foreign, _item("generated", FAILED_ID), _item("recolor", UNFILED_ID)):
        response = await client.put(TRASH, json={"items": [local, invalid]})
        assert response.status_code == 404
        assert not await _list(client, folder="trash")

    for path in (TRASH, RESTORE):
        too_many = [_item("generated", uuid4()) for _ in range(101)]
        assert (await client.put(path, json={"items": too_many})).status_code == 422

    await _change(client, TRASH, [local], 1)
    assert not await _list(client, folder="trash", headers=OTHER)
    await _change(client, TRASH, [foreign], 1, headers=OTHER)
    for headers in (None, OTHER):
        response = await client.put(RESTORE, json={"items": [local, foreign]}, headers=headers)
        assert response.status_code == 404
    assert set(await _list(client, folder="trash")) == {("generated", str(SHARED_ID))}
    assert set(await _list(client, folder="trash", headers=OTHER)) == {
        ("generated", str(FOREIGN_ID))
    }


async def test_trash_blocks_new_sources_but_preserves_existing_template_receipts(
    client, db_engine, monkeypatch
):
    monkeypatch.setattr(gallery_template_store, "_verify_product_upload", AsyncMock())
    monkeypatch.setattr("mediaforge.auth.tenant.get_engine", lambda: db_engine)
    templates = gallery_template_store.GalleryTemplateStore(db_engine)
    recolors = RecolorStore(db_engine)
    tenant_id = WORKSPACE.tenant_id
    job_path = f"{ROOT}/jobs/{JOB}"
    product = TemplateBatchProduct(
        image_url=f"/api/v1/files/uploads/{tenant_id}/{'a' * 32}.png",
        sku_id="new-sku",
        product_name="New product",
        model_preference="auto",
    )

    async def submit(key, asset_ids):
        return await templates.create_batch(WORKSPACE, UUID(int=0), key, asset_ids, "", product)

    key = uuid4()
    original, pending = await submit(key, [SHARED_ID])
    assert len(pending) == 1
    assert original["items"][0]["job_id"] in pending
    sources = await recolors.source_assets(tenant_id, [SHARED_ID], source_job_id=JOB)
    assert set(sources) == {SHARED_ID}

    await _change(client, TRASH, [_item("generated", SHARED_ID)], 1)
    response = await client.get(job_path, params={"sku_id": SKU})
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["items"]] == [str(UNFILED_ID)]
    for source_job_id in (None, JOB):
        with pytest.raises(RecolorError) as exc:
            await recolors.source_assets(tenant_id, [SHARED_ID], source_job_id=source_job_id)
        assert exc.value.status == 422
    receipt, pending = await submit(uuid4(), [SHARED_ID, UNFILED_ID])
    blocked, accepted = receipt["items"]
    assert blocked == {
        "asset_id": str(SHARED_ID),
        "job_id": None,
        "error": gallery_template_store.UNAVAILABLE_ASSET,
    }
    assert accepted["job_id"] in pending
    assert len(pending) == 1
    assert await submit(key, [SHARED_ID]) == (original, {})

    await _change(client, RESTORE, [_item("generated", SHARED_ID)], 1)
    assert set(await recolors.source_assets(tenant_id, [SHARED_ID])) == {SHARED_ID}
    receipt, pending = await submit(uuid4(), [SHARED_ID])
    assert receipt["items"][0]["job_id"] in pending

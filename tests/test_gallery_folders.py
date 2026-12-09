from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, Request

from mediaforge.db import tables
from mediaforge.gateway.dependencies import get_tenant_only
from mediaforge.gateway.routers import gallery
from mediaforge.models.tenant import Tenant, TenantPlan

ROOT = "/api/v1/gallery"
FOLDERS = f"{ROOT}/folders"
MOVE = f"{FOLDERS}/items"
WORKSPACE = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_WORKSPACE = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
OTHER = {"workspace": "other"}
SHARED_ID = UUID("a0000000-0000-4000-8000-000000000001")
GENERATED_ONLY = UUID("a0000000-0000-4000-8000-000000000002")
FAILED_ASSET = UUID("a0000000-0000-4000-8000-000000000003")
DEMO_ASSET = UUID("a0000000-0000-4000-8000-000000000004")
FOREIGN_ASSET = UUID("a0000000-0000-4000-8000-000000000005")
PENDING_RECOLOR = UUID("a0000000-0000-4000-8000-000000000006")
CREATED_AT = datetime(2026, 12, 1, tzinfo=UTC)


def _item(kind, image_id):
    return {"kind": kind, "id": str(image_id)}


def _image_folders(page):
    return {(row["kind"], row["id"]): row["folder_id"] for row in page["items"]}


async def _create(client, name, **kwargs):
    response = await client.post(FOLDERS, json={"name": name}, **kwargs)
    assert response.status_code == 201, response.text
    return response.json()


async def _list_images(client, **params):
    response = await client.get(ROOT, params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_manual_approved_failed_asset_is_listed_and_marked_in_gallery(client, db_engine):
    async with db_engine.begin() as conn:
        await conn.execute(tables.AssetTable.__table__.update().where(
            tables.AssetTable.__table__.c.asset_id == FAILED_ASSET,
        ).values(platform="temu"))
        await conn.execute(tables.AssetReviewTable.__table__.insert().values(
            asset_id=FAILED_ASSET, decision="approved", reasons=[],
            note="人工通过机器质检失败素材", final=True, reviewer_id=uuid4(), updated_at=CREATED_AT,
        ))

    page = await _list_images(client, kind="generated")
    item, = [row for row in page["items"] if row["id"] == str(FAILED_ASSET)]
    assert item["manual_approved"] is True
    assert item["review_status"] == "approved" and item["is_final"] is True
    assert item["template_eligible"] is True


@pytest_asyncio.fixture
async def client(db_engine):
    job_id, demo_job_id, foreign_job_id, recolor_job_id = (uuid4() for _ in range(4))
    async with db_engine.begin() as conn:
        await conn.execute(
            tables.TenantTable.__table__.insert(),
            [
                {"tenant_id": tenant_id, "name": "Test workspace", "api_key_hash": "test"}
                for tenant_id in (WORKSPACE, OTHER_WORKSPACE)
            ],
        )
        await conn.execute(
            tables.JobTable.__table__.insert(),
            [
                {
                    "job_id": job,
                    "tenant_id": tenant_id,
                    "source": source,
                    "total_skus": 1,
                    "input_data": {},
                }
                for job, tenant_id, source in (
                    (job_id, WORKSPACE, "batch"),
                    (demo_job_id, WORKSPACE, "demo"),
                    (foreign_job_id, OTHER_WORKSPACE, "batch"),
                )
            ],
        )
        await conn.execute(
            tables.AssetTable.__table__.insert(),
            [
                {
                    "asset_id": image_id,
                    "tenant_id": tenant_id,
                    "job_id": job,
                    "sku_id": "GEN-A",
                    "output_type": "main_image",
                    "file_path": f"/generated/{image_id}.png",
                    "model_used": "test-model",
                    "status": status,
                    "created_at": CREATED_AT,
                }
                for image_id, tenant_id, job, status in (
                    (SHARED_ID, WORKSPACE, job_id, tables.AssetStatus.success),
                    (GENERATED_ONLY, WORKSPACE, job_id, tables.AssetStatus.success),
                    (FAILED_ASSET, WORKSPACE, job_id, tables.AssetStatus.failed),
                    (DEMO_ASSET, WORKSPACE, demo_job_id, tables.AssetStatus.success),
                    (FOREIGN_ASSET, OTHER_WORKSPACE, foreign_job_id, tables.AssetStatus.success),
                )
            ],
        )
        await conn.execute(
            tables.RecolorJobTable.__table__.insert().values(
                id=recolor_job_id,
                tenant_id=WORKSPACE,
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
            tables.RecolorVersionTable.__table__.insert(),
            [
                {
                    "id": image_id,
                    "job_id": recolor_job_id,
                    "kind": "image",
                    "color_id": "blue",
                    "slot_id": "front",
                    "version": version,
                    "requested_by": uuid4(),
                    "status": status,
                    "file_key": f"recolors/{image_id}.png",
                    "created_at": CREATED_AT,
                }
                for image_id, version, status in (
                    (SHARED_ID, 1, "ready"),
                    (PENDING_RECOLOR, 2, "queued"),
                )
            ],
        )

    async def workspace(request: Request) -> Tenant:
        tenant_id = OTHER_WORKSPACE if request.headers.get("workspace") == "other" else WORKSPACE
        return Tenant(tenant_id=tenant_id, name="Test workspace", plan=TenantPlan.pro)

    app = FastAPI()
    app.include_router(gallery.router)
    app.dependency_overrides[get_tenant_only] = workspace
    app.dependency_overrides[gallery.get_gallery_engine] = lambda: db_engine
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def test_folder_crud_and_names_are_workspace_scoped(client):
    assert (await client.get(FOLDERS)).json() == {"folders": []}
    zulu = await _create(client, "  Zulu  ")
    alpha = await _create(client, "Alpha")
    foreign = await _create(client, "Alpha", headers=OTHER)
    assert set(zulu) == {"id", "name", "created_at"}
    assert str(UUID(zulu["id"])) == zulu["id"]
    assert datetime.fromisoformat(zulu["created_at"]).isoformat() == zulu["created_at"]
    assert zulu["name"] == "Zulu"
    assert (await client.get(FOLDERS)).json() == {"folders": [alpha, zulu]}
    assert (await client.get(FOLDERS, headers=OTHER)).json() == {"folders": [foreign]}
    assert (await client.post(FOLDERS, json={"name": " Alpha "})).status_code == 409
    assert (await client.post(FOLDERS, json={"name": "   "})).status_code == 422

    path = f"{FOLDERS}/{zulu['id']}"
    assert (await client.patch(path, json={"name": "Alpha"})).status_code == 409
    assert (await client.patch(path, json={"name": "Stolen"}, headers=OTHER)).status_code == 404
    assert (await client.delete(path, headers=OTHER)).status_code == 404
    renamed = await client.patch(path, json={"name": " Archive "})
    assert renamed.status_code == 200
    assert renamed.json() == {**zulu, "name": "Archive"}
    assert (await client.delete(path)).status_code == 204
    assert (await client.delete(path)).status_code == 404
    assert (await client.get(FOLDERS)).json() == {"folders": [alpha]}


async def test_folder_filters_pagination_moves_and_delete_keep_source_images(client):
    first = (await _create(client, "First"))["id"]
    second = (await _create(client, "Second"))["id"]
    generated = _item("generated", SHARED_ID)
    recolor = _item("recolor", SHARED_ID)
    another = _item("generated", GENERATED_ONLY)
    initial = await _list_images(client)
    assert initial == await _list_images(client, folder="all")
    assert [(row["kind"], row["id"], row["folder_id"]) for row in initial["items"]] == [
        ("generated", str(SHARED_ID), None),
        ("generated", str(GENERATED_ONLY), None),
        ("recolor", str(SHARED_ID), None),
    ]
    assert initial["has_more"] is False

    response = await client.put(MOVE, json={"folder_id": first, "items": [generated] * 100})
    assert response.status_code == 200 and response.json() == {"moved": 1}
    assert _image_folders(await _list_images(client, folder="unfiled")) == {
        ("generated", str(GENERATED_ONLY)): None,
        ("recolor", str(SHARED_ID)): None,
    }
    response = await client.put(MOVE, json={"folder_id": first, "items": [recolor, another]})
    assert response.status_code == 200 and response.json() == {"moved": 2}
    page = await _list_images(client, folder=first, kind="generated", q=" GEN-A ", limit=1)
    assert _image_folders(page) == {("generated", str(SHARED_ID)): first}
    assert page["has_more"] is True
    page = await _list_images(client, folder=first, kind="generated", q="GEN-A", limit=1, offset=1)
    assert _image_folders(page) == {("generated", str(GENERATED_ONLY)): first}
    assert page["has_more"] is False
    assert _image_folders(await _list_images(client, folder=first, q="REC-B")) == {
        ("recolor", str(SHARED_ID)): first,
    }

    response = await client.put(MOVE, json={"folder_id": second, "items": [generated]})
    assert response.status_code == 200 and response.json() == {"moved": 1}
    response = await client.put(MOVE, json={"folder_id": second, "items": [generated]})
    assert response.status_code == 200 and response.json() == {"moved": 0}
    assert _image_folders(await _list_images(client, folder=second)) == {
        ("generated", str(SHARED_ID)): second,
    }
    deleted = await client.delete(f"{FOLDERS}/{first}")
    assert deleted.status_code == 204 and deleted.content == b""
    assert (await _list_images(client, folder=first))["items"] == []
    assert _image_folders(await _list_images(client, folder="unfiled")) == {
        ("generated", str(GENERATED_ONLY)): None,
        ("recolor", str(SHARED_ID)): None,
    }
    response = await client.put(MOVE, json={"folder_id": None, "items": [recolor, generated]})
    assert response.status_code == 200 and response.json() == {"moved": 1}
    assert await _list_images(client, folder="unfiled") == initial


@pytest.mark.parametrize(
    ("kind", "image_id"),
    [
        ("generated", FAILED_ASSET),
        ("generated", DEMO_ASSET),
        ("generated", FOREIGN_ASSET),
        ("recolor", PENDING_RECOLOR),
        ("recolor", GENERATED_ONLY),
    ],
)
async def test_ineligible_image_rolls_back_entire_move(client, kind, image_id):
    old = (await _create(client, "Old"))["id"]
    destination = (await _create(client, "Destination"))["id"]
    generated = _item("generated", SHARED_ID)
    response = await client.put(MOVE, json={"folder_id": old, "items": [generated]})
    assert response.status_code == 200
    before = await _list_images(client)
    selections = [generated, _item("generated", GENERATED_ONLY), _item(kind, image_id)]
    for folder_id in (destination, None):
        response = await client.put(MOVE, json={"folder_id": folder_id, "items": selections})
        assert response.status_code == 404
        assert await _list_images(client) == before


async def test_foreign_destination_and_invalid_request_do_not_move_images(client):
    foreign = (await _create(client, "Other workspace", headers=OTHER))["id"]
    generated = _item("generated", SHARED_ID)
    original = await _list_images(client)
    response = await client.put(MOVE, json={"folder_id": foreign, "items": [generated]})
    assert response.status_code == 404
    foreign_item = _item("generated", FOREIGN_ASSET)
    response = await client.put(
        MOVE, json={"folder_id": foreign, "items": [foreign_item]}, headers=OTHER
    )
    assert response.status_code == 200 and response.json() == {"moved": 1}
    assert (await _list_images(client, folder=foreign))["items"] == []
    assert (await client.get(ROOT, params={"folder": "not-a-folder"})).status_code == 422

    for items in ([generated] * 101, [_item("video", SHARED_ID)], [_item("generated", "bad-id")]):
        response = await client.put(MOVE, json={"folder_id": None, "items": items})
        assert response.status_code == 422
    assert await _list_images(client) == original

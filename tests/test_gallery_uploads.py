from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine

from mediaforge.db.tables import Base, TenantTable
from mediaforge.gateway.routers import gallery, upload


@pytest.mark.asyncio
async def test_upload_image_creates_gallery_item_in_named_folder(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    tenant_id = uuid4()
    storage = SimpleNamespace()
    saved = []

    async def save_gallery_upload(scope, upload_id, data, extension):
        saved.append((scope, upload_id, data, extension))
        return f"/api/v1/files/gallery/uploads/{scope}/{upload_id}.{extension}"

    storage.save_gallery_upload = save_gallery_upload
    image_bytes = b""
    async def get_internal(key):
        return image_bytes if key.endswith(".png") else None
    storage.get_internal = get_internal
    storage.content_type_for_key = lambda _key: "image/png"
    monkeypatch.setattr(gallery, "get_gallery_engine", lambda: engine)
    monkeypatch.setattr(gallery, "get_storage", lambda: storage)
    monkeypatch.setattr(upload, "get_storage", lambda: storage)
    app = FastAPI()
    app.include_router(gallery.router)
    app.include_router(upload.router)

    def tenant(_request: Request):
        return SimpleNamespace(tenant_id=tenant_id)

    app.dependency_overrides[gallery.get_tenant_only] = tenant
    app.dependency_overrides[upload.get_tenant_only] = tenant
    content = BytesIO()
    Image.new("RGB", (8, 8), "red").save(content, format="PNG")
    image_bytes = content.getvalue()
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(TenantTable.__table__.insert().values(
                tenant_id=tenant_id, name="Test", api_key_hash="test",
            ))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/gallery/uploads",
                data={"folder_name": "Campaign"},
                files={"file": ("look.png", content.getvalue(), "image/png")},
            )
            assert response.status_code == 201, response.text
            item = response.json()
            assert item["kind"] == "uploaded" and item["original_name"] == "look.png"
            assert saved[0][0] == str(tenant_id) and saved[0][3] == "png"

            listing = await client.get("/api/v1/gallery", params={
                "kind": "uploaded", "folder": item["folder_id"],
            })
            assert listing.status_code == 200, listing.text
            [listed] = listing.json()["items"]
            assert listed["id"] == item["id"]
            assert listed["template_eligible"] is False
            assert listed["file_url"] == item["file_url"]
            file_response = await client.get(listed["file_url"])
            assert file_response.status_code == 200
            assert file_response.content == image_bytes

            moved = await client.put("/api/v1/gallery/folders/items", json={
                "folder_id": None, "items": [{"kind": "uploaded", "id": item["id"]}],
            })
            assert moved.status_code == 200 and moved.json()["moved"] == 1
            trashed = await client.put("/api/v1/gallery/trash", json={
                "items": [{"kind": "uploaded", "id": item["id"]}],
            })
            assert trashed.status_code == 200 and trashed.json()["changed"] == 1
            trash_listing = await client.get("/api/v1/gallery", params={
                "kind": "uploaded", "folder": "trash",
            })
            assert [row["id"] for row in trash_listing.json()["items"]] == [item["id"]]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_upload_gallery_rejects_non_image(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    tenant_id = uuid4()
    monkeypatch.setattr(gallery, "get_gallery_engine", lambda: engine)
    app = FastAPI()
    app.include_router(gallery.router)
    app.dependency_overrides[gallery.get_tenant_only] = lambda _request: SimpleNamespace(tenant_id=tenant_id)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(TenantTable.__table__.insert().values(
                tenant_id=tenant_id, name="Test", api_key_hash="test",
            ))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/gallery/uploads",
                data={"folder_name": "Campaign"},
                files={"file": ("look.png", b"not an image", "image/png")},
            )
        assert response.status_code == 422
    finally:
        await engine.dispose()

from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import create_async_engine

from mediaforge.db import product_catalog, product_store
from mediaforge.db.product_store import build_product_record
from mediaforge.db.tables import Base, HiddenPublicProductTable, ProductTable, TenantTable
from mediaforge.gateway.routers import products


@pytest.fixture
async def catalog(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    owners = [uuid4(), uuid4()]
    private, other, public, pending = [
        build_product_record(
            {
                "product_id": sku,
                "category": "shared" if owner is None else "tenant",
                "description": "Original description",
            },
            document_id=f"{owner or 'global'}:{sku}",
            tenant_id=str(owner) if owner else None,
            visibility="private" if owner else "global",
            source_type="test",
            search_text="sample",
            image_url="https://example.test/primary.jpg",
            gallery_image_urls=["https://example.test/gallery.jpg"],
            index_status=status,
        )
        for owner, sku, status in [
            (owners[0], "QA/01", "indexed"),
            (owners[1], "QA/01", "indexed"),
            (None, "QA/01", "indexed"),
            (owners[0], "QA/02", "pending"),
        ]
    ]
    table = ProductTable.__table__
    tenants = TenantTable.__table__
    store = SimpleNamespace(delete=AsyncMock())
    redis = SimpleNamespace(incr=AsyncMock())
    monkeypatch.setattr(products, "get_engine", lambda: engine)
    monkeypatch.setattr(products, "get_settings", lambda: SimpleNamespace(minio_public_base_url="/api/v1/files"))
    monkeypatch.setattr(product_catalog, "get_engine", lambda: engine)
    monkeypatch.setattr(products, "get_vector_store", lambda: store)
    monkeypatch.setattr(products, "get_redis", AsyncMock(return_value=redis))
    app = FastAPI()
    app.include_router(products.router)

    def test_tenant(request: Request):
        index = 1 if request.headers.get("X-Test-Tenant") == "other" else 0
        return SimpleNamespace(tenant_id=owners[index])

    app.dependency_overrides[products.get_tenant_only] = test_tenant

    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                Base.metadata.create_all, tables=[tenants, table, HiddenPublicProductTable.__table__]
            )
            await connection.execute(
                tenants.insert(),
                [{"tenant_id": owner, "name": "Fixture", "api_key_hash": ""} for owner in owners],
            )
            await connection.execute(table.insert(), [private, other, public, pending])
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            ids = [row["document_id"] for row in (private, other, public, pending)]
            yield client, store, redis, ids
    finally:
        await engine.dispose()


async def test_delete_removes_only_own_private_product(catalog):
    client, store, redis, (private, other, public, pending) = catalog
    for target, status in [(other, 404), (public, 404), (pending, 409), (private, 204), (private, 404)]:
        response = await client.delete(f"/api/v1/products/{quote(target, safe='')}")
        assert response.status_code == status
    store.delete.assert_awaited_once_with(private)
    redis.incr.assert_awaited_once()
    response = await client.get("/api/v1/products/summary")
    assert response.json() == {
        "global_count": 1, "private_count": 1, "indexing_count": 1, "failed_count": 0,
    }


async def test_delete_keeps_product_when_index_removal_fails(catalog):
    client, store, redis, (private, *_) = catalog
    store.delete.side_effect = TimeoutError
    response = await client.delete(f"/api/v1/products/{quote(private, safe='')}")
    assert response.status_code == 503
    redis.incr.assert_not_awaited()
    response = await client.get("/api/v1/products?scope=private")
    assert response.json()["total"] == 2


async def test_hide_and_restore_public_product_for_one_tenant(catalog):
    client, store, _, (private, _, public, _) = catalog
    base = "/api/v1/products"
    public_url = f"{base}/visibility/{quote(public, safe='')}"
    private_url = f"{base}/visibility/{quote(private, safe='')}"
    other_tenant = {"X-Test-Tenant": "other"}

    assert (await client.put(private_url, json={"hidden": True})).status_code == 404
    for _ in range(2):
        assert (await client.put(public_url, json={"hidden": True})).status_code == 204

    assert (await client.get(base)).json()["total"] == 2
    assert (await client.get(f"{base}?scope=global")).json()["total"] == 0
    assert (await client.get(f"{base}/summary")).json()["global_count"] == 0
    assert (await client.get(f"{base}/filters")).json()["categories"] == ["tenant"]
    assert (await client.get(f"{base}/categories?scope=global")).json()["categories"] == []
    assert (await client.get(f"{base}/filters?scope=hidden")).json()["categories"] == ["shared"]
    hidden = (await client.get(f"{base}?scope=hidden")).json()["products"]
    assert [(row["document_id"], row["hidden"]) for row in hidden] == [(public, True)]
    assert (await client.get(f"{base}?scope=global", headers=other_tenant)).json()["total"] == 1
    assert (await client.get(f"{base}?scope=hidden", headers=other_tenant)).json()["total"] == 0
    assert (await client.put(public_url, json={"hidden": False}, headers=other_tenant)).status_code == 204
    assert (await client.get(f"{base}?scope=hidden")).json()["total"] == 1

    for _ in range(2):
        assert (await client.put(public_url, json={"hidden": False})).status_code == 204
    restored = (await client.get(f"{base}?scope=global")).json()["products"]
    assert [(row["document_id"], row["hidden"]) for row in restored] == [(public, False)]
    assert (await client.get(f"{base}?scope=hidden")).json()["total"] == 0
    store.delete.assert_not_awaited()


async def test_rename_own_private_product_updates_catalog_search_only(catalog):
    client, store, redis, (private, *_) = catalog
    base = "/api/v1/products"
    search = {"q": "capsule"}
    before = next(
        row for row in (await client.get(base)).json()["products"] if row["document_id"] == private
    )
    assert before["display_title"] is None
    assert (await client.get(base, params=search)).json()["total"] == 0

    response = await client.put(
        f"{base}/title", json={"document_id": private, "display_title": "  Winter Capsule  "}
    )
    assert response.status_code == 200
    assert response.json() == {"display_title": "Winter Capsule"}

    results = (await client.get(base, params=search)).json()
    assert results["total"] == 1
    [product] = results["products"]
    assert product == {**before, "display_title": "Winter Capsule", "updated_at": product["updated_at"]}
    assert (await client.get(base, params=search, headers={"X-Test-Tenant": "other"})).json()["total"] == 0
    store.delete.assert_not_awaited()
    redis.incr.assert_not_awaited()


@pytest.mark.parametrize("reset_title", [None, " \t "])
async def test_product_title_reset_removes_catalog_search_match(catalog, reset_title):
    client, _, _, (private, *_) = catalog
    base = "/api/v1/products"
    payload = {"document_id": private, "display_title": "Winter Capsule"}
    assert (await client.put(f"{base}/title", json=payload)).status_code == 200

    response = await client.put(f"{base}/title", json={**payload, "display_title": reset_title})
    assert response.status_code == 200
    assert response.json() == {"display_title": None}
    assert (await client.get(base, params={"q": "capsule"})).json()["total"] == 0
    product = next(
        row for row in (await client.get(base)).json()["products"] if row["document_id"] == private
    )
    assert product["display_title"] is None


async def test_rename_rejects_other_tenant_and_public_products(catalog):
    client, _, _, (_, other, public, _) = catalog
    base = "/api/v1/products"
    for document_id in (other, public):
        response = await client.put(
            f"{base}/title", json={"document_id": document_id, "display_title": "Not owned"}
        )
        assert response.status_code == 404

    visible = (await client.get(base, headers={"X-Test-Tenant": "other"})).json()["products"]
    assert {row["document_id"]: row["display_title"] for row in visible} == {other: None, public: None}


async def test_rename_rejects_invalid_document_ids_and_titles(catalog):
    client, _, _, (private, *_) = catalog
    for payload in (
        {"document_id": "", "display_title": "New title"},
        {"document_id": " \t ", "display_title": "New title"},
        {"document_id": "x" * 161, "display_title": "New title"},
        {"document_id": private, "display_title": "x" * 161},
        {"document_id": private},
    ):
        response = await client.put("/api/v1/products/title", json=payload)
        assert response.status_code == 422


async def test_product_note_persists_in_private_catalog_and_search(catalog):
    client, store, redis, (private, *_) = catalog
    base = "/api/v1/products"
    note = "Sample on cedar shelf"
    lookup = {"document_id": private}
    search = {"q": "CEDAR"}
    other_tenant = {"X-Test-Tenant": "other"}
    before = (await client.get(f"{base}/lookup", params=lookup)).json()
    assert before["product_note"] is None
    assert (await client.get(base, params=search)).json()["total"] == 0

    response = await client.put(f"{base}/note", json={**lookup, "product_note": f"  {note} \t"})
    assert response.status_code == 200
    assert response.json() == {"product_note": note}

    results = (await client.get(base, params=search)).json()
    assert results["total"] == 1
    [product] = results["products"]
    assert product == {**before, "product_note": note, "updated_at": product["updated_at"]}
    assert (await client.get(f"{base}/lookup", params=lookup)).json()["product_note"] == note
    assert (await client.get(base, params=search, headers=other_tenant)).json()["total"] == 0
    assert (await client.get(f"{base}/lookup", params=lookup, headers=other_tenant)).status_code == 404
    store.delete.assert_not_awaited()
    redis.incr.assert_not_awaited()


@pytest.mark.parametrize("reset_note", [None, "", " \t\n "])
async def test_product_note_reset_removes_catalog_search_match(catalog, reset_note):
    client, _, _, (private, *_) = catalog
    base = "/api/v1/products"
    payload = {"document_id": private, "product_note": "Sample on cedar shelf"}
    assert (await client.put(f"{base}/note", json=payload)).status_code == 200

    response = await client.put(f"{base}/note", json={**payload, "product_note": reset_note})
    assert response.status_code == 200
    assert response.json() == {"product_note": None}
    assert (await client.get(base, params={"q": "cedar"})).json()["total"] == 0
    visible = (await client.get(base, params={"scope": "private"})).json()["products"]
    assert next(row for row in visible if row["document_id"] == private)["product_note"] is None


async def test_product_note_update_rejects_other_tenant_and_public_products(catalog):
    client, _, _, (private, other, public, _) = catalog
    base = "/api/v1/products"
    other_tenant = {"X-Test-Tenant": "other"}
    for document_id, headers in ((other, {}), (public, {}), (private, other_tenant)):
        response = await client.put(
            f"{base}/note",
            json={"document_id": document_id, "product_note": "Not owned"},
            headers=headers,
        )
        assert response.status_code == 404

    for headers in ({}, other_tenant):
        visible = (await client.get(base, headers=headers)).json()["products"]
        assert all(row["product_note"] is None for row in visible)


async def test_add_uploaded_photo_to_own_private_product(catalog):
    client, _, _, (private, other, public, _) = catalog
    uploaded_url = f"/api/v1/files/uploads/{private.split(':', 1)[0]}/{'a' * 32}.png"
    response = await client.put(
        "/api/v1/products/photos", json={"document_id": private, "url": uploaded_url}
    )
    assert response.status_code == 200
    expected = ["https://example.test/gallery.jpg", uploaded_url]
    assert response.json() == {"gallery_image_urls": expected}
    assert (await client.put(
        "/api/v1/products/photos", json={"document_id": private, "url": uploaded_url}
    )).json() == {"gallery_image_urls": expected}

    for document_id in (other, public):
        assert (await client.put(
            "/api/v1/products/photos", json={"document_id": document_id, "url": uploaded_url}
        )).status_code == 404
    assert (await client.put(
        "/api/v1/products/photos",
        json={"document_id": private, "url": "https://evil.example/image.png"},
    )).status_code == 422


async def test_product_note_update_validates_length_and_nul(catalog):
    client, _, _, (private, *_) = catalog
    base = "/api/v1/products"
    lookup = {"document_id": private}
    max_note = "记" * 500
    response = await client.put(f"{base}/note", json={**lookup, "product_note": max_note})
    assert response.status_code == 200
    assert response.json() == {"product_note": max_note}

    for payload in (
        {**lookup, "product_note": max_note + "记"},
        {**lookup, "product_note": "bad\0note"},
        lookup,
    ):
        response = await client.put(f"{base}/note", json=payload)
        assert response.status_code == 422
    assert (await client.get(f"{base}/lookup", params=lookup)).json()["product_note"] == max_note


async def test_product_note_survives_reimport(catalog, monkeypatch):
    client, _, _, (private, *_) = catalog
    base = "/api/v1/products"
    lookup = {"document_id": private}
    note = "Sample on cedar shelf"
    assert (await client.put(f"{base}/note", json={**lookup, "product_note": note})).status_code == 200

    monkeypatch.setattr(product_store, "get_engine", products.get_engine)
    monkeypatch.setattr(product_store, "insert", sqlite_insert)
    owner, sku = private.split(":", 1)
    record = build_product_record(
        {"product_id": sku, "description": "Reimported description", "product_note": "From import"},
        document_id=private,
        tenant_id=owner,
        visibility="private",
        source_type="test",
        search_text="sample",
    )
    assert "product_note" not in record
    await product_store.upsert_products([record])

    product = (await client.get(f"{base}/lookup", params=lookup)).json()
    assert product["description"] == "Reimported description"
    assert product["product_note"] == note

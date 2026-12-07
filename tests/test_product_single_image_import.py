import io
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from mediaforge.db import product_import_store
from mediaforge.db.tables import ProductImportRowTable, ProductTable, TenantTable
from mediaforge.gateway.routers import products, rag
from mediaforge.gateway.middleware.defense import PromptInjectionMiddleware

INGEST = "/api/v1/rag/ingest/image"
HISTORY = "/api/v1/rag/imports"


def _photo(image_format="PNG", mime="png"):
    photo = io.BytesIO()
    Image.new("RGB", (20, 20), "blue").save(photo, format=image_format)
    content = photo.getvalue()
    return f"image/{mime}", content


async def _submit(client, fields, image, content_type="image/png"):
    return await client.post(INGEST, data=fields, files={"image": ("photo.png", image, content_type)})


@pytest.mark.asyncio
async def test_single_image_creates_private_product_and_tracked_import_without_overwriting(db_engine, monkeypatch):
    tenant, other = uuid4(), uuid4()
    queued_batch = uuid4()
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(product_import_store, "get_session", maker.begin)
    monkeypatch.setattr(rag, "get_engine", lambda: db_engine)
    monkeypatch.setattr(products, "get_engine", lambda: db_engine)
    monkeypatch.setattr(rag.limiter, "enabled", False)
    async with maker.begin() as session:
        session.add_all([TenantTable(tenant_id=item, name="Test", api_key_hash="test") for item in (tenant, other)])
    await product_import_store.create_batch(queued_batch, tenant, [{"product_id": "queued", "_row_number": 1}])

    staged = {}

    async def stage(key, content):
        staged[key] = content

    monkeypatch.setattr(rag, "get_storage", lambda: SimpleNamespace(put_internal=stage))
    app = FastAPI()
    app.add_middleware(PromptInjectionMiddleware)
    app.include_router(rag.router)
    app.include_router(products.router)
    current = SimpleNamespace(tenant_id=tenant)
    app.dependency_overrides[rag.get_tenant_only] = lambda: current
    _, image_bytes = _photo()
    data = {"sku": " SKU-001 ", "name": " 商品名称 "}
    scope = "/api/v1/products?scope=private"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await _submit(client, {**data, "sku": "queued"}, image_bytes)).status_code == 409
        assert not staged
        response = await _submit(client, data, image_bytes)
        assert response.status_code == 202, response.text
        receipt = response.json()
        assert receipt["accepted"] == 1
        batch_id = receipt["batch_id"]
        assert list(staged.values()) == [image_bytes]
        photo_key = next(iter(staged))
        assert photo_key.startswith(f"internal/product-imports/{tenant}/{batch_id}/")
        history = (await client.get(f"{HISTORY}/{batch_id}")).json()
        assert [(row["sku"], row["status"]) for row in history["rows"]] == [("SKU-001", "pending")]

        async with maker.begin() as session:
            claim = await session.scalar(select(ProductImportRowTable).where(ProductImportRowTable.sku == "SKU-001"))
            assert claim.inputs["_staged_photos"] == [{"key": photo_key, "ext": ".png"}]
            claim.status = "complete"
        assert (await _submit(client, {**data, "name": "不覆盖"}, image_bytes)).status_code == 409
        assert len(staged) == 1
        product = (await client.get(scope)).json()["products"][0]
        assert (product["sku_code"], product["display_title"], product["category"], product["visibility"]) == (
            "SKU-001", "商品名称", "服装", "private",
        )

        current.tenant_id = other
        assert (await client.get(f"{HISTORY}/{batch_id}")).status_code == 404
        assert (await client.get(scope)).json()["products"] == []
        response = await _submit(client, {**data, "category": "外套"}, image_bytes)
        assert response.status_code == 202, response.text
        assert (await client.get(scope)).json()["products"][0]["category"] == "外套"


@pytest.mark.asyncio
async def test_single_image_validation_and_storage_failure_do_not_create_a_product(db_engine, monkeypatch):
    tenant = uuid4()
    monkeypatch.setattr(rag, "get_engine", lambda: db_engine)
    monkeypatch.setattr(rag.limiter, "enabled", False)
    monkeypatch.setattr(rag, "get_settings", lambda: SimpleNamespace(max_upload_size=1024))
    attempted = []

    async def unavailable(key, content):
        attempted.append(key)
        raise OSError("storage unavailable")

    monkeypatch.setattr(rag, "get_storage", lambda: SimpleNamespace(put_internal=unavailable))
    async with db_engine.begin() as connection:
        await connection.execute(TenantTable.__table__.insert().values(tenant_id=tenant, name="Test", api_key_hash="test"))
    app = FastAPI()
    app.include_router(rag.router)
    app.dependency_overrides[rag.get_tenant_only] = lambda: SimpleNamespace(tenant_id=tenant)
    _, image_bytes = _photo()
    data = {"sku": "SKU-001", "name": "商品名称"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        for update, content, mime, expected in (
            ({"sku": " "}, image_bytes, "image/png", 422),
            ({"sku": "../path"}, image_bytes, "image/png", 422),
            ({"name": " "}, image_bytes, "image/png", 422),
            ({}, image_bytes, "text/plain", 415),
            ({}, b"not an image", "image/png", 422),
            ({}, image_bytes, "image/jpeg", 422),
            ({}, b"x" * 2048, "image/png", 413),
        ):
            response = await _submit(client, {**data, **update}, content, mime)
            assert response.status_code == expected, response.text
        assert attempted == []
        assert (await _submit(client, data, image_bytes)).status_code == 503

    assert len(attempted) == 1
    async with db_engine.connect() as connection:
        assert await connection.scalar(select(ProductTable.document_id)) is None
        assert await connection.scalar(select(ProductImportRowTable.batch_id)) is None


@pytest.mark.parametrize(("fmt", "mime", "ext"), [("JPEG", "jpeg", ".jpg"), ("PNG", "png", ".png"), ("WEBP", "webp", ".webp")])
def test_single_image_accepts_supported_formats(fmt, mime, ext):
    content_type, content = _photo(fmt, mime)
    assert rag._read_single_image(content, content_type, 1024) == (content, ext)

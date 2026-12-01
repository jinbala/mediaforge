import base64
import io
import json
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker

from mediaforge.db import product_import_store
from mediaforge.gateway.routers import rag
from mediaforge.orchestrator import product_import
from mediaforge.rag import product_share


@pytest.mark.asyncio
async def test_busy_import_sku_does_not_block_other_skus_or_tenants(db_engine, monkeypatch):
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(product_import_store, "get_session", maker.begin)
    tenant, other = uuid4(), uuid4()
    row = {"product_id": "busy", "_row_number": 1}
    await product_import_store.create_batch(uuid4(), tenant, [row])
    active = await product_import_store.claim_row()
    await product_import_store.create_batch(uuid4(), tenant, [row, {"product_id": "free", "_row_number": 2}])
    await product_import_store.create_batch(uuid4(), other, [row])
    assert (await product_import_store.claim_row())["sku"] == "free"
    assert (await product_import_store.claim_row())["tenant_id"] == other
    assert await product_import_store.claim_row() is None
    assert await product_import_store.save_progress(active, {}, status="complete")
    assert (await product_import_store.claim_row())["sku"] == "busy"


@pytest.mark.asyncio
async def test_tracked_import_reuses_photo_checkpoints_across_storage_and_index_failures(db_engine, monkeypatch):
    tenant, other_tenant, batch = uuid4(), uuid4(), uuid4()
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(product_import_store, "get_session", maker.begin)
    reads, writes, indexed = [], [], []

    async def read(key):
        reads.append(key)
        if key == "detail" and reads.count("detail") == 1:
            raise OSError("temporary storage failure")
        return key.encode()

    async def save(scope, sku, data, extension, **options):
        assert scope == str(tenant) and sku == "fixture-1" and extension == ".jpg"
        writes.append((data, options))
        return f"https://fixture.test/{data.decode()}.jpg"

    async def index(rows, **options):
        indexed.append(options["prepared_images"])
        if len(indexed) == 1:
            raise ValueError("temporary index failure")
        return 1

    class StatusSession:
        async def scalar(self, _):
            return "indexed"

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def status_session():
        yield StatusSession()

    monkeypatch.setattr(product_import, "get_storage", lambda: SimpleNamespace(get_internal=read, save_rag_product_image=save))
    monkeypatch.setattr(product_import, "embed_and_upsert", index)
    monkeypatch.setattr(product_import, "get_session", status_session)
    await product_import_store.create_batch(batch, tenant, [{
        "product_id": "fixture-1", "_row_number": 8,
        "_staged_photos": [{"key": key, "ext": ".jpg"} for key in ("cover", "back", "detail")],
    }])

    async def verify(status, saved_images):
        receipt = (await product_import_store.get_batch(tenant, batch))["rows"][0]
        assert (receipt["sku"], receipt["row_number"], receipt["status"], receipt["saved_images"]) == (
            "fixture-1", 8, status, saved_images,
        )
        assert await product_import_store.get_batch(other_tenant, batch) is None
        assert not await product_import_store.retry_row(other_tenant, batch, "fixture-1")

    assert await product_import.process_import_rows() == 1
    await verify("storage_failed", 2)
    assert await product_import_store.retry_row(tenant, batch, "fixture-1")
    assert not await product_import_store.retry_row(tenant, batch, "fixture-1")
    assert await product_import.process_import_rows() == 1
    await verify("index_failed", 3)
    assert await product_import_store.retry_row(tenant, batch, "fixture-1")
    assert await product_import.process_import_rows() == 1
    await verify("complete", 3)
    assert [item[0] for item in writes] == [b"cover", b"back", b"detail"]
    assert writes[0][1] == {"gallery_photo": False, "immutable_cover": True}
    assert indexed[0] == indexed[1]


@pytest.fixture
def imports(monkeypatch):
    app = FastAPI()
    app.include_router(rag.router)
    app.dependency_overrides[rag.get_tenant_only] = lambda: SimpleNamespace(tenant_id="tenant")
    monkeypatch.setattr(rag, "get_settings", lambda: SimpleNamespace(max_upload_size=1024 * 1024))
    monkeypatch.setattr(rag.limiter, "enabled", False)
    writes = []

    async def index(*args):
        writes.append(args)

    monkeypatch.setattr(rag, "_embed_and_upsert", index)

    async def existing(tenant, skus):
        if "540" not in skus:
            return {}
        return {"540": {
            **rag.normalize_product_fields({"category": "裙装", "style": "通勤", "color": "红", "price": "25.00"}),
            "image_url": "old-cover.jpg",
            "gallery_image_urls": ["old-back.jpg", "old-detail.jpg"],
        }}

    monkeypatch.setattr(rag, "_existing_products", existing)
    return TestClient(app), writes


def test_share_preview_reads_product_cover_without_submitting(imports, monkeypatch):
    client, writes = imports
    short_url = "https://v.douyin.com/a_B-23/"
    cover_url = "https://p3-item.ecombdimg.com/img/ecom-shop-material/cover.png"
    cover = io.BytesIO()
    Image.new("RGB", (800, 800)).save(cover, format="PNG")
    title = '牛仔裤，"浅色"'
    detail = urlencode({"id": "3853123", "goods_detail": json.dumps({
        "title": title, "img": {"url_list": [cover_url]},
    })})
    forwarded_urls = []

    def upstream(request):
        url = str(request.url)
        forwarded_urls.append(url)
        if url == short_url:
            return httpx.Response(302, headers={"location": f"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?{detail}"})
        assert url == cover_url
        return httpx.Response(200, content=cover.getvalue())

    async_client = httpx.AsyncClient
    monkeypatch.setattr(product_share.httpx, "AsyncClient", lambda **options: async_client(transport=httpx.MockTransport(upstream), **options))
    response = client.post("/api/v1/rag/ingest/link/preview", json={"text": r"【抖音商城】https\://v.douyin.com/a_B-23/ 牛仔裤"})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "product_id": "DY-3853123",
        "title": title,
        "image_data": "data:image/png;base64," + base64.b64encode(cover.getvalue()).decode("ascii"),
        "gallery_image_data": [],
    }
    assert forwarded_urls == [short_url, cover_url]
    assert writes == []


def test_amazon_ingest_enqueues_only_selected_images_in_cover_order(imports, monkeypatch):
    client, writes = imports
    queued = []

    async def create_batch(batch_id, tenant, rows):
        queued.append((batch_id, tenant, rows))

    monkeypatch.setattr(rag.imports, "create_batch", create_batch)
    endpoint = "/api/v1/rag/ingest/amazon"
    cover = "https://m.media-amazon.com/images/I/back.jpg"
    other = "https://images-na.ssl-images-amazon.com/images/I/front.jpg"
    selection = {"asin": "B0CR5NHMB2", "title": "Yoga pants", "images": [cover, other]}
    response = client.post(endpoint, json={"products": [selection]})
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == 1
    batch_id, tenant, rows = queued.pop()
    assert response.json()["batch_id"] == str(batch_id) and tenant == "tenant"
    assert rows == [{
        "product_id": "AMAZON-B0CR5NHMB2", "_row_number": 1,
        "description": "Yoga pants\nhttps://www.amazon.com/dp/B0CR5NHMB2",
        "_amazon_photos": [cover, other],
    }]

    for rejected in ([], [selection, selection], [{**selection, "images": []}],
                     [{**selection, "images": ["https://example.test/cover.jpg"]}]):
        assert client.post(endpoint, json={"products": rejected}).status_code == 422
    assert not queued and not writes


@pytest.mark.asyncio
async def test_amazon_import_retries_only_unsaved_photos(monkeypatch):
    from contextlib import asynccontextmanager

    source = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(source, format="PNG")
    content = source.getvalue()
    downloads, saves, progress, indexed = [], [], [], []
    internal = {}

    async def download(url):
        downloads.append(url)
        if url == "back" and downloads.count(url) == 1:
            raise OSError("temporary download failure")
        return content

    async def stash(key, data):
        internal[key] = data

    async def cached(key):
        return internal.get(key)

    async def save(scope, sku, data, ext, **flags):
        assert data == content and ext == ".png"
        saves.append(flags)
        return f"https://fixture.test/{len(saves)}.png"

    async def checkpoint(claim, stored, *, status="running", issue=None):
        progress.append(status)
        claim["stored_images"] = dict(stored)
        return True

    async def index(rows, *, prepared_images, **kwargs):
        indexed.append(prepared_images[rows[0]["product_id"]])

    async def get_status(_):
        return "indexed"

    @asynccontextmanager
    async def status_session():
        yield SimpleNamespace(scalar=get_status)

    storage = SimpleNamespace(put_internal=stash, get_internal=cached, save_rag_product_image=save)
    monkeypatch.setattr(product_import, "get_storage", lambda: storage)
    monkeypatch.setattr(product_import, "load_amazon_reference", download)
    monkeypatch.setattr(product_import.store, "save_progress", checkpoint)
    monkeypatch.setattr(product_import, "embed_and_upsert", index)
    monkeypatch.setattr(product_import, "get_session", status_session)
    sku = "AMAZON-B0CR5NHMB2"
    claim = {"tenant_id": uuid4(), "batch_id": uuid4(), "sku": sku, "stored_images": {},
             "inputs": {"product_id": sku, "_amazon_photos": ["front", "back"]}}

    await product_import._process_row(claim)
    assert progress[-1] == "storage_failed" and set(claim["stored_images"]) == {"0"}
    assert not indexed
    await product_import._process_row(claim)
    assert progress[-1] == "complete"
    assert downloads == ["front", "back", "back"]
    assert saves == [{"gallery_photo": False, "immutable_cover": True},
                     {"gallery_photo": True, "immutable_cover": False}]
    encoded, cover, gallery = indexed[0]
    assert encoded == "data:image/png;base64," + base64.b64encode(content).decode()
    assert (cover, gallery) == ("https://fixture.test/1.png", ["https://fixture.test/2.png"])


def test_share_preview_handles_pdd_and_rejects_unexpected_redirect(imports, monkeypatch):
    client, writes = imports
    forwarded_urls = []

    def upstream(request):
        forwarded_urls.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://127.0.0.1/ecommerce/trade/detail/index.html"})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(product_share.httpx, "AsyncClient", lambda **options: async_client(transport=httpx.MockTransport(upstream), **options))
    endpoint = "/api/v1/rag/ingest/link/preview"
    pdd = client.post(endpoint, json={"text": "https://mobile.yangkeduo.com/goods.html?ps=abc"})
    assert pdd.status_code == 422
    assert "拼多多" in pdd.json()["detail"]
    assert forwarded_urls == []
    assert client.post(endpoint, json={"text": "https://v.douyin.com/abc/"}).status_code == 422
    assert forwarded_urls == ["https://v.douyin.com/abc/"]
    assert writes == []


def test_17zwd_preview_reads_available_gallery_in_source_order(imports, monkeypatch):
    client, writes = imports
    product_url = "https://cs.17zwd.com/item/168390742"
    cover_url = "https://img03-gms.17zwd.com/imgextra/123/cover.jpg"
    unavailable = "https://img03-gms.17zwd.com/imgextra/123/missing.jpg"
    gallery_urls = [
        "https://img03-gms.17zwd.com/imgextra/123/detail-1.jpg",
        "https://img03-gms.17zwd.com/imgextra/123/detail-2.jpg",
    ]
    images = {}
    for color, url in zip(["blue", "red", "green"], [cover_url, *gallery_urls]):
        output = io.BytesIO()
        Image.new("RGB", (80, 80), color).save(output, format="JPEG")
        images[url] = output.getvalue()

    async def read_page(url):
        assert url == product_url
        return "加绒弯刀裤", [cover_url, "https://example.com/cover.jpg", unavailable, *gallery_urls, cover_url]

    def upstream(request):
        assert request.headers["Referer"] == product_url
        url = str(request.url)
        if url == unavailable:
            return httpx.Response(404)
        return httpx.Response(200, content=images[url])

    def data_url(url):
        return "data:image/jpeg;base64," + base64.b64encode(images[url]).decode("ascii")

    async_client = httpx.AsyncClient
    monkeypatch.setattr(product_share.zwd, "read_product", read_page)
    monkeypatch.setattr(product_share.httpx, "AsyncClient", lambda **options: async_client(transport=httpx.MockTransport(upstream), **options))
    response = client.post("/api/v1/rag/ingest/link/preview", json={"text": f"17网分享 {product_url}?action=1"})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "product_id": "17ZWD-168390742",
        "title": "加绒弯刀裤",
        "image_data": data_url(cover_url),
        "gallery_image_data": [data_url(url) for url in gallery_urls],
    }
    assert writes == []


def test_ingest_accepts_ordered_gallery_and_rejects_missing_photo(imports):
    client, writes = imports
    files = [
        ("file", ("product.csv", b"product_id,category,style,color\r\nA,,,\r\n")),
        ("images", ("first.jpg", b"first")),
        ("images", ("second.jpg", b"second")),
        ("images", ("third.jpg", b"third")),
    ]
    path = "/api/v1/rag/ingest"
    missing = client.post(path, files=files, data={"image_assignments": '{"A":["first.jpg","missing.jpg"]}'})
    assert missing.status_code == 422
    assert "missing.jpg" in missing.json()["detail"]
    assert writes == []

    result = client.post(path, files=files, data={"image_assignments": '{"A":["first.jpg","third.jpg","second.jpg"]}'})
    assert result.status_code == 200, result.text
    assert result.json()["accepted"] == 1
    rows, _, _ = writes[0]
    assert rows[0]["image_path"] == "first.jpg"
    assert rows[0]["gallery_image_paths"] == ["third.jpg", "second.jpg"]


def test_17zwd_preview_reports_login_for_manual_fallback(imports, monkeypatch):
    client, writes = imports

    async def read_page(url):
        raise product_share.zwd.PageUnavailable("17 网要求登录后查看该商品。")

    monkeypatch.setattr(product_share.zwd, "read_product", read_page)
    response = client.post("/api/v1/rag/ingest/link/preview", json={"text": "https://cs.17zwd.com/item/168390742"})
    assert response.status_code == 422
    assert "要求登录" in response.json()["detail"]
    assert writes == []


@pytest.mark.parametrize("excel", [False, True])
def test_preview_and_complete_import_with_assigned_images(imports, excel):
    client, writes = imports
    records = [
        ("product_id", "category", "style", "color", "image_path", "image_url"),
        (540, "裙装", "通勤", "蓝", r"C:\photos\PIC.JPG", ""),
        ("B", "裙装", "通勤", "红", "", ""),
        ("C", "裙装", "通勤", "白", "other.png", "https://example.com/c.png"),
        (540, "重复", "通勤", "蓝", "", ""),
        (None, "无 SKU", "通勤", "白", "", ""),
    ]
    if excel:
        workbook = Workbook()
        for row in records:
            workbook.active.append(row)
        content = io.BytesIO()
        workbook.save(content)
        catalog = ("catalog.xlsx", content.getvalue())
    else:
        catalog = ("catalog.csv", "\n".join(",".join(str(cell) if cell is not None else "" for cell in row) for row in records).encode("gb18030"))

    response = client.post("/api/v1/rag/ingest/preview", files={"file": catalog})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["skipped"] == 2
    assert preview["total"] == 5
    assert [issue["row_number"] for issue in preview["issues"]] == [5, 6]
    assert preview["rows"][0]["existing"] is True
    assert preview["rows"][0]["overwrite"] == {
        "fields": [
            {"field": "color", "previous": "红", "replacement": "蓝"},
            {"field": "price", "previous": "25.00", "replacement": None},
        ],
        "existing_cover": True,
        "existing_gallery_count": 2,
    }
    assert preview["rows"][1]["overwrite"] is None
    assert [row["product_id"] for row in preview["rows"]] == ["540", "B", "C"]
    assert preview["rows"][0]["image_name"] == "pic.jpg"
    assert preview["rows"][2]["has_image_url"] is True
    assert writes == []

    response = client.post("/api/v1/rag/ingest", files={"file": catalog, "images": ("PIC.JPG", b"legacy")})
    assert response.status_code == 422
    assert "B（未填写图片文件名）" in response.json()["detail"]
    assert "540" not in response.json()["detail"]
    assert writes == []

    response = client.post(
        "/api/v1/rag/ingest",
        files=[("file", catalog), ("images", ("image-1.jpg", b"first")), ("images", ("image-2.jpg", b"second"))],
        data={"image_assignments": json.dumps({"540": "image-1.jpg", "B": "image-2.jpg", "C": "image-2.jpg"})},
    )
    assert response.status_code == 200, response.text
    assert response.json()["accepted"] == 3
    rows, tenant, uploaded = writes[0]
    assert tenant == "tenant"
    assert [(row["image_path"], row["image_url"]) for row in rows] == [
        ("image-1.jpg", ""), ("image-2.jpg", ""), ("image-2.jpg", ""),
    ]
    assert uploaded["image-1.jpg"][0] == b"first"
    assert uploaded["image-2.jpg"][0] == b"second"

    partial = client.post(
        "/api/v1/rag/ingest", files={"file": catalog, "images": ("PIC.JPG", b"partial")},
        data={"only_valid": "true"},
    )
    assert partial.status_code == 200, partial.text
    assert partial.json()["accepted"] == 2
    assert [row["product_id"] for row in writes[-1][0]] == ["540", "C"]


def test_preview_reports_invalid_excel_and_missing_headers(imports):
    client, writes = imports
    corrupt = client.post("/api/v1/rag/ingest/preview", files={"file": ("bad.xlsx", b"not a file")})
    assert corrupt.status_code == 422
    missing = client.post("/api/v1/rag/ingest/preview", files={"file": ("bad.csv", b"product_id,image_path\n1,image.jpg")})
    assert missing.status_code == 422
    assert "category, color, style" in missing.json()["detail"]
    assert writes == []

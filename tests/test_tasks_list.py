import os

os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("OPENROUTER_API_KEY", "test-key")
import mediaforge.config  # noqa: E402

mediaforge.config.clear_settings_cache()

import asyncio  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
from io import BytesIO  # noqa: E402
import json  # noqa: E402
from unittest.mock import AsyncMock, Mock  # noqa: E402
from uuid import UUID, uuid4, uuid5  # noqa: E402
from zipfile import ZipFile  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402
from fakeredis.aioredis import FakeRedis  # noqa: E402
from fastapi import Depends, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from kombu.exceptions import OperationalError  # noqa: E402
from PIL import Image  # noqa: E402
from sqlalchemy import select, update  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from mediaforge.db import AssetStatus  # noqa: E402
from mediaforge.db.job_store import JobStore  # noqa: E402
from mediaforge.db.tables import AuditLogTable, Base, JobItemTable, JobTable  # noqa: E402
from mediaforge.gateway.dependencies import (  # noqa: E402
    get_job_store,
    get_current_principal,
    get_current_user,
    get_tenant_only,
)
from mediaforge.gateway.main import app  # noqa: E402
from mediaforge.gateway.routers import task_review  # noqa: E402
from mediaforge.models.job import AssetOutput, BatchSubmitPayload, GenerationContext, SkuInput  # noqa: E402
from mediaforge.models.tenant import Tenant, TenantPlan  # noqa: E402
from mediaforge.models.user import User  # noqa: E402
from mediaforge.orchestrator import dispatcher, onboarding  # noqa: E402
from mediaforge.orchestrator import nodes, tasks as worker_tasks  # noqa: E402
from mediaforge.storage import MinioStorage  # noqa: E402
from mediaforge.workers.image.base import BaseImageWorker  # noqa: E402

TENANT_ID = UUID("550e8400-e29b-41d4-a716-446655440000")
OTHER_TENANT_ID = UUID("660e8400-e29b-41d4-a716-446655440001")


def _make_payload() -> BatchSubmitPayload:
    return BatchSubmitPayload(
        skus=[
            SkuInput(
                sku_id="SKU-001",
                product_image_url="https://example.com/img.jpg",
                product_name="Dress",
                category="apparel",
                target_platforms=["amazon"],
                output_types=["main_image"],
                market="US",
            )
        ]
    )


@pytest_asyncio.fixture
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    redis = FakeRedis(decode_responses=True)
    store = JobStore(engine, redis)
    tenant = Tenant(
        tenant_id=TENANT_ID,
        name="Test Pro",
        api_key_hash="",
        plan=TenantPlan.pro,
    )

    async def override_get_tenant_only(_principal=Depends(lambda: None)):
        return tenant

    async def override_get_job_store():
        return store

    app.dependency_overrides[get_tenant_only] = override_get_tenant_only
    user = User(user_id=uuid4(), tenant_id=TENANT_ID, email="operator@example.test")
    app.dependency_overrides[get_current_principal] = lambda: (user, tenant)
    app.dependency_overrides[get_job_store] = override_get_job_store

    test_client = TestClient(app)
    test_client.store = store
    try:
        yield test_client
    finally:
        app.dependency_overrides.clear()
        await redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_http_detail_keeps_qc_attempt_then_reports_terminal_failure_without_sse(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku_id = payload.skus[0].sku_id
    job_id = await store.create_job(str(TENANT_ID), payload)
    route = f"/api/v1/tasks/{job_id}"
    await store.start_job(job_id)
    assert await store.start_job_item(job_id, sku_id)
    slot = dict(job_id=job_id, tenant_id=str(TENANT_ID), sku_id=sku_id,
                output_type="main_image", platform="amazon", model_used="test", status=AssetStatus.failed)
    qc_error = '生成图质量检查未通过: {"product_consistency":30}'
    await store.add_asset(**slot, file_path="/qc-attempt.png", error_msg=qc_error)

    running = client.get(route).json()
    assert (running["status"], running["done_skus"], running["finished_at"]) == ("running", 0, None)
    assert (running["job_items"][0]["status"], running["job_items"][0]["failed_assets"]) == ("running", 0)
    qc_asset, = running["assets"]
    assert (qc_asset["file_path"], qc_asset["error_msg"]) == ("/qc-attempt.png", qc_error)

    publish = AsyncMock(side_effect=ConnectionError("progress transport unavailable"))
    monkeypatch.setattr(store.redis, "publish", publish)
    await store.add_asset(**slot, error_msg="Connection error.")
    await store.complete_job_item(job_id, sku_id, completed_assets=0, failed_assets=1, error_msg="Connection error.")
    publish.assert_awaited_once()
    assert json.loads(publish.call_args.args[1])["event"] == "done"

    terminal = client.get(route).json()
    assert terminal["status"] == "failed"
    assert terminal["done_skus"] == 1
    assert terminal["finished_at"]
    item, = terminal["job_items"]
    assert (item["status"], item["failed_assets"], item["error_msg"]) == ("failed", 1, "Connection error.")
    assert qc_asset in terminal["assets"]
    assert {(asset["file_path"], asset["error_msg"]) for asset in terminal["assets"]} == {
        ("/qc-attempt.png", qc_error), (None, "Connection error."),
    }


@pytest.mark.asyncio
async def test_retry_task_reuses_failed_skus_and_deduplicates_requests(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    successful = payload.skus[0]
    failed = successful.model_copy(update={"sku_id": "SKU-002", "ref_sku_id": "REF-001"})
    partial = successful.model_copy(update={"sku_id": "SKU-003"})
    payload.skus.extend([failed, partial])
    original_id = await store.create_job(str(TENANT_ID), payload)
    await store.add_asset(
        job_id=original_id,
        tenant_id=str(TENANT_ID),
        sku_id=successful.sku_id,
        output_type="main_image",
        model_used="openai/gpt-image-2",
        status=AssetStatus.success,
        file_path="https://example.com/result.png",
    )
    await store.complete_job_item(original_id, successful.sku_id, completed_assets=1, failed_assets=0)
    await store.complete_job_item(original_id, failed.sku_id, completed_assets=0, failed_assets=1)
    await store.complete_job_item(original_id, partial.sku_id, completed_assets=1, failed_assets=1)
    original = await store.get_job(original_id)
    original_assets = await store.get_assets_for_job(original_id)
    publish = Mock()
    monkeypatch.setattr(dispatcher.process_sku, "apply_async", publish)

    path = f"/api/v1/tasks/{original_id}/retry"
    first = client.post(path)
    second = client.post(path)

    assert first.status_code == second.status_code == 202
    assert first.json() == second.json()
    retry_id = first.json()["job_id"]
    assert retry_id != original_id
    retry = await store.get_job(retry_id)
    expected_payload = payload.model_copy(update={"skus": [failed, partial]})
    assert retry["input_data"] == expected_payload.model_dump(mode="json")
    assert retry["source"] == "retry"
    assert publish.call_count == 2
    for queued, sku in zip(publish.call_args_list, expected_payload.skus, strict=True):
        assert queued.kwargs["args"] == [
            retry_id,
            str(TENANT_ID),
            sku.model_dump(mode="json"),
            payload.image_model.value,
            payload.video_model.value,
        ]
        assert queued.kwargs["queue"] == payload.priority
    assert await store.get_job(original_id) == original
    assert await store.get_assets_for_job(original_id) == original_assets
    history = client.get(f"/api/v1/tasks/{original_id}/exception-history").json()["items"]
    assert [(event["action"], event["retry_job_id"]) for event in history] == [("task_retry", retry_id)]
    assert history[0]["actor_id"] is not None
    await store.complete_job_item(retry_id, failed.sku_id, completed_assets=1, failed_assets=0)
    await store.complete_job_item(retry_id, partial.sku_id, completed_assets=0, failed_assets=1)
    exceptions = client.get("/api/v1/tasks/exceptions").json()["items"]
    assert [(event["job_id"], event["sku_id"]) for event in exceptions] == [(retry_id, partial.sku_id)]
    overview = client.get("/api/v1/tasks/overview").json()
    assert [entry["job_id"] for entry in overview["attention_jobs"]] == [retry_id]


@pytest.mark.asyncio
async def test_overview_finds_old_actionable_failures_beyond_latest_hundred(client):
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=8)

    def job_row(created_at, status, **changes):
        return dict(job_id=uuid4(), tenant_id=TENANT_ID, source="batch", idempotency_key=None,
                    total_skus=1, input_data={}, created_at=created_at, status=status) | changes

    recent = [job_row(now - timedelta(seconds=i), "done" if i else "running") for i in range(101)]
    eligible = [job_row(old - timedelta(seconds=i), "failed") for i in range(9)]
    legacy = job_row(old + timedelta(minutes=1), "failed")
    retried = job_row(old + timedelta(minutes=1), "partial_fail")
    legacy_retry = job_row(old + timedelta(minutes=2), "running", source="retry",
                           idempotency_key=f"retry:{legacy['job_id']}")
    finished_retry = job_row(old + timedelta(minutes=2), "done", source="retry",
                             idempotency_key=f"retry:{retried['job_id']}")
    foreign_retry = job_row(now, "pending", tenant_id=OTHER_TENANT_ID, source="retry",
                            idempotency_key=f"retry:{eligible[0]['job_id']}")
    async with client.store.engine.begin() as connection:
        await connection.execute(JobTable.__table__.insert(), [
            *recent, *eligible, legacy, retried, legacy_retry, finished_retry, foreign_retry,
            job_row(now, "failed", tenant_id=OTHER_TENANT_ID), job_row(now, "failed", source="demo"),
        ])
        await connection.execute(JobItemTable.__table__.insert(), [
            dict(job_id=retried["job_id"], sku_id="SKU-001", status="failed"),
            dict(job_id=finished_retry["job_id"], sku_id="SKU-001", status="done"),
            dict(job_id=eligible[1]["job_id"], sku_id="SKU-001", status="failed"),
        ])

    response = client.get("/api/v1/tasks/overview")
    assert response.status_code == 200, response.text
    overview = response.json()
    assert [row["job_id"] for row in overview["attention_jobs"]] == [str(row["job_id"]) for row in eligible[:8]]
    assert [row["job_id"] for row in overview["recent_jobs"]] == [str(row["job_id"]) for row in recent[:10]]
    assert [row["job_id"] for row in overview["active_jobs"]] == [str(recent[0]["job_id"])]
    assert overview["metrics"]["task_count_7d"] == len(recent)
    assert overview["metrics"]["active_jobs"] == 2


@pytest.mark.asyncio
async def test_retry_task_can_recover_after_queue_publish_failure(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku_id = payload.skus[0].sku_id
    original_id = await store.create_job(str(TENANT_ID), payload)
    await store.complete_job_item(original_id, sku_id, completed_assets=0, failed_assets=1)
    publish = Mock(side_effect=OperationalError("Queue unavailable"))
    monkeypatch.setattr(dispatcher.process_sku, "apply_async", publish)

    first = client.post(f"/api/v1/tasks/{original_id}/retry")
    assert first.status_code == 202
    retry_id = first.json()["job_id"]
    retry = await store.get_job(retry_id)
    assert retry["status"] == "running"
    assert retry["done_skus"] == 0
    assert (await store.get_job_items(retry_id))[0]["status"] == "dispatch_unknown"

    publish.side_effect = None
    second = client.post(f"/api/v1/tasks/{original_id}/retry")
    assert second.status_code == 202
    assert second.json()["job_id"] == retry_id
    table = JobItemTable.__table__
    async with store.engine.begin() as connection:
        await connection.execute(update(table).where(table.c.job_id == UUID(retry_id)).values(
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=3),
        ))
    await dispatcher.dispatch_job_items(store, retry_id, str(TENANT_ID), payload)
    assert publish.call_count == 2
    assert publish.call_args_list[0].kwargs["task_id"] == publish.call_args_list[1].kwargs["task_id"]
    assert await store.start_job_item(retry_id, sku_id)
    assert not await store.start_job_item(retry_id, sku_id)


@pytest.mark.asyncio
async def test_partial_dispatch_and_controls_preserve_running_skus(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    payload.skus.extend(payload.skus[0].model_copy(update={"sku_id": code}) for code in ("SKU-002", "SKU-003"))
    job_id = await store.create_job(str(TENANT_ID), payload)
    publish = Mock(side_effect=[None, OperationalError("Lost acknowledgement"), None])
    monkeypatch.setattr(dispatcher.process_sku, "apply_async", publish)
    await dispatcher.dispatch_job_items(store, job_id, str(TENANT_ID), payload)
    assert {item["sku_id"]: item["status"] for item in await store.get_job_items(job_id)} == {
        "SKU-001": "queued", "SKU-002": "dispatch_unknown", "SKU-003": "queued",
    }
    assert await store.start_job_item(job_id, "SKU-001")
    path = f"/api/v1/tasks/{job_id}/control"
    assert client.post(path, json={"action": "pause"}).json()["affected_skus"] == 2
    assert not await store.start_job_item(job_id, "SKU-002")
    await store.complete_job_item(job_id, "SKU-001", completed_assets=1, failed_assets=0)
    assert client.post(path, json={"action": "cancel"}).json()["affected_skus"] == 2
    assert client.post(path, json={"action": "resume"}).status_code == 409
    assert {item["status"] for item in await store.get_job_items(job_id)} == {"done", "cancelled"}
    assert (await store.get_job(job_id))["done_skus"] == 3


@pytest.mark.asyncio
async def test_review_and_export_only_selected_final_version(client, monkeypatch):
    store = client.store
    user = User(user_id=uuid4(), tenant_id=TENANT_ID, email="review@example.test")
    tenant = Tenant(tenant_id=TENANT_ID, name="Test", api_key_hash="", plan=TenantPlan.pro)
    app.dependency_overrides[get_current_principal] = lambda: (user, tenant)
    payload = _make_payload()
    payload.skus[0].output_types.append("detail_page")
    job_id = await store.create_job(str(TENANT_ID), payload)
    prefix = f"assets/{TENANT_ID}/{job_id}/"
    version_ids = [await store.add_asset(
        job_id=job_id, tenant_id=str(TENANT_ID), sku_id=payload.skus[0].sku_id,
        output_type="main_image", platform="amazon", model_used=f"model-{index}",
        status=AssetStatus.success, file_path=f"/api/v1/files/{prefix}{index}.png",
    ) for index in range(2)]
    storage = Mock(public_base_url="")
    storage.get_internal = AsyncMock(return_value=b"image-bytes")
    monkeypatch.setattr(task_review, "get_storage", lambda: storage)
    route = f"/api/v1/tasks/{job_id}"
    for version_id in version_ids:
        response = client.put(f"{route}/reviews/{version_id}", json={"decision": "approved", "final": True})
        assert response.status_code == 200, response.text
    records = client.get(f"{route}/reviews").json()["reviews"]
    assert [row["asset_id"] for row in records if row["final"]] == [version_ids[1]]
    assert client.post(f"{route}/export", json={}).status_code == 409
    response = client.post(f"{route}/export", json={"allow_partial": True})
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert len(manifest["missing"]) == 3
        assert [item["asset_id"] for item in manifest["files"]] == [version_ids[1]]
        assert len(archive.namelist()) == 2
    assert storage.get_internal.await_args_list[-1].args == (f"{prefix}1.png",)


@pytest.mark.asyncio
@pytest.mark.parametrize("first_size, second, length, allow_partial, status, bytes_read", [
    pytest.param(4, b"oversize", 8, True, 413, 0, id="known-length-overflow"),
    pytest.param(4, b"oversize", None, True, 413, 5, id="unknown-length-overflow"),
    pytest.param(8, b"oversize", None, True, 413, 1, id="no-budget-left"),
    pytest.param(4, b"fits", None, False, 200, 4, id="exact-fit"),
    pytest.param(8, None, None, False, 409, 0, id="missing-at-limit"),
    pytest.param(8, None, None, True, 200, 0, id="missing-at-limit-partial"),
])
async def test_export_bounds_storage_reads(client, monkeypatch, first_size, second, length, allow_partial, status, bytes_read):
    store = client.store
    payload = _make_payload()
    payload.skus.append(payload.skus[0].model_copy(update={"sku_id": "SKU-002"}))
    job_id = await store.create_job(str(TENANT_ID), payload)
    route = f"/api/v1/tasks/{job_id}"
    keys = [f"assets/{TENANT_ID}/{job_id}/{sku.sku_id}.png" for sku in payload.skus]
    for sku, key in zip(payload.skus, keys, strict=True):
        asset_id = await store.add_asset(
            job_id=job_id, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
            output_type="main_image", platform="amazon", model_used="test",
            status=AssetStatus.success, file_path=f"/api/v1/files/{key}",
        )
        response = client.put(f"{route}/reviews/{asset_id}", json={"decision": "approved", "final": True})
        assert response.status_code == 200, response.text

    first_body = BytesIO(b"a" * first_size)
    first_stream = AsyncMock()
    first_stream.read.side_effect = first_body.read
    second_body = BytesIO(second or b"")
    second_stream = AsyncMock()
    second_stream.read.side_effect = second_body.read
    s3 = AsyncMock()
    s3.__aenter__.return_value = s3
    s3.get_object.side_effect = [
        {"Body": first_stream, "ContentLength": first_size},
        {"Body": second_stream, "ContentLength": length} if second is not None
        else ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject"),
    ]
    storage = object.__new__(MinioStorage)
    storage.bucket = "media"
    storage.public_base_url = ""
    monkeypatch.setattr(storage, "_client", lambda: s3)
    monkeypatch.setattr(task_review, "get_storage", lambda: storage)
    monkeypatch.setattr(task_review, "MAX_EXPORT_BYTES", 8)

    response = client.post(f"{route}/export", json={"allow_partial": allow_partial})
    assert response.status_code == status, response.text
    assert [call.kwargs["Key"] for call in s3.get_object.await_args_list] == keys
    assert second_body.tell() == bytes_read
    if second is not None:
        second_stream.__aexit__.assert_awaited_once()
    if not bytes_read:
        second_stream.read.assert_not_awaited()
    if status == 200:
        with ZipFile(BytesIO(response.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert [archive.read(row["file"]) for row in manifest["files"]] == (
                [first_body.getvalue(), second] if second is not None else [first_body.getvalue()]
            )
        assert [row["reason"] for row in manifest["missing"]] == (["定稿文件缺失"] if second is None else [])
    elif status == 409:
        assert response.json()["detail"]["missing"][0]["reason"] == "定稿文件缺失"
    else:
        assert "256 MB" in response.json()["detail"]


@pytest.mark.asyncio
async def test_review_sample_and_delivery_roles(client, monkeypatch):
    data = {}

    async def save_upload(tenant_id, upload_id, content, extension):
        assert content.startswith(b"\x89PNG")
        return f"/api/v1/files/uploads/{tenant_id}/{upload_id}.{extension}"

    async def save_asset(tenant_id, job_id, asset_id, content):
        key = f"assets/{tenant_id}/{job_id}/{asset_id}.png"
        data[key] = content
        return f"/api/v1/files/{key}"

    storage = Mock(public_base_url="")
    storage.save_upload = AsyncMock(side_effect=save_upload)
    storage.save_asset = AsyncMock(side_effect=save_asset)
    storage.get_internal = AsyncMock(side_effect=lambda key, *, max_bytes: data.get(key))
    monkeypatch.setattr(onboarding, "get_storage", lambda: storage)
    monkeypatch.setattr(task_review, "get_storage", lambda: storage)
    tenant = Tenant(tenant_id=TENANT_ID, name="Test", api_key_hash="", plan=TenantPlan.pro)
    operator = User(user_id=uuid4(), tenant_id=TENANT_ID, email="operator@example.test", role="operator")
    reviewer = User(user_id=uuid4(), tenant_id=TENANT_ID, email="reviewer@example.test", role="reviewer")
    app.dependency_overrides[get_current_user] = lambda: operator
    app.dependency_overrides[get_current_principal] = lambda: (operator, tenant)
    sample_path = "/api/v1/tasks/review-sample"
    first = client.post(sample_path)
    assert first.status_code == 200, first.text
    assert client.post(sample_path).json() == first.json()
    assert storage.save_asset.await_count == 2
    job_id = first.json()["job_id"]
    route = f"/api/v1/tasks/{job_id}"
    job = client.get(route).json()
    assert job["is_demo"]
    version_ids = {asset["asset_id"] for asset in job["assets"]}
    wrong = str(uuid5(UUID(job_id), "color-changed"))
    correct = str(uuid5(UUID(job_id), "color-preserved"))
    assert version_ids == {wrong, correct}
    assert client.put(f"{route}/reviews/{correct}", json={"decision": "approved", "final": True}).status_code == 403
    assert client.get(f"{route}/diagnostics").status_code == 403
    app.dependency_overrides[get_current_principal] = lambda: (reviewer, tenant)
    assert client.put(f"{route}/reviews/{wrong}", json={"decision": "revise", "reasons": ["color"]}).status_code == 200
    assert client.put(f"{route}/reviews/{correct}", json={"decision": "approved", "final": True}).status_code == 200
    exported = client.post(f"{route}/export", json={})
    assert exported.status_code == 200, exported.text
    with ZipFile(BytesIO(exported.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert [row["asset_id"] for row in manifest["files"]] == [correct]
    assert client.get(f"{route}/reviews").json()["exports"][0]["user_id"] == str(reviewer.user_id)


@pytest.mark.asyncio
async def test_manual_approval_accepts_failed_file_and_audits_reviewer(client):
    store = client.store
    payload = _make_payload()
    job_id = await store.create_job(str(TENANT_ID), payload)
    asset_id = await store.add_asset(
        job_id=job_id, tenant_id=str(TENANT_ID), sku_id=payload.skus[0].sku_id,
        output_type="main_image", platform="amazon", model_used="test",
        status=AssetStatus.failed, file_path="/qc-failed.png", error_msg="生成图质量检查未通过: {\"product_consistency\":30}",
    )
    non_qc_id = await store.add_asset(
        job_id=job_id, tenant_id=str(TENANT_ID), sku_id=payload.skus[0].sku_id,
        output_type="main_image", platform="temu", model_used="test",
        status=AssetStatus.failed, file_path="/provider-failed.png", error_msg="provider error",
    )
    route = f"/api/v1/tasks/{job_id}/reviews/{asset_id}/manual-approve"
    non_qc_route = f"/api/v1/tasks/{job_id}/reviews/{non_qc_id}/manual-approve"

    assert client.post(route).status_code == 403
    reviewer = User(
        user_id=uuid4(), tenant_id=TENANT_ID, email="reviewer@example.test", role="reviewer",
    )
    tenant = Tenant(tenant_id=TENANT_ID, name="Test Pro", api_key_hash="", plan=TenantPlan.pro)
    app.dependency_overrides[get_current_principal] = lambda: (reviewer, tenant)
    assert client.post(non_qc_route).status_code == 409
    assert client.put(
        f"/api/v1/tasks/{job_id}/reviews/{asset_id}",
        json={"decision": "approved", "final": True},
    ).status_code == 409

    approved = client.post(route)
    assert approved.status_code == 200, approved.text
    assert approved.json()["manual_approved"] is True
    assert approved.json()["decision"] == "approved" and approved.json()["final"] is True
    review = client.get(f"/api/v1/tasks/{job_id}/reviews").json()["reviews"][0]
    assert (review["decision"], review["final"], review["note"], review["reviewer_id"]) == (
        "approved", True, "人工通过机器质检失败素材", str(reviewer.user_id),
    )
    async with store.engine.connect() as conn:
        action = await conn.scalar(select(AuditLogTable.__table__.c.action).where(
            AuditLogTable.__table__.c.action == "asset_manual_approval",
        ))
    assert action == "asset_manual_approval"
    assert client.get(f"/api/v1/tasks/{job_id}").json()["assets"][0]["status"] == "failed"


@pytest.mark.asyncio
async def test_reviewed_success_repairs_only_returned_version_after_resume(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku = payload.skus[0]
    sku.target_platforms.append("pinduoduo")
    job = await store.create_job(str(TENANT_ID), payload)
    route = f"/api/v1/tasks/{job}"
    ids = {}
    for platform in sku.target_platforms:
        ids[platform] = await store.add_asset(job_id=job, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
            output_type="main_image", model_used="fixture", platform=platform,
            status=AssetStatus.success, file_path=f"/{platform}.png")
    await store.complete_job_item(job, sku.sku_id, completed_assets=2, failed_assets=0)
    assert client.put(f"{route}/reviews/{ids['amazon']}", json={"decision": "approved", "final": True}).status_code == 200
    assert client.put(f"{route}/reviews/{ids['pinduoduo']}", json={"decision": "revise", "note": "保留花纹"}).status_code == 200
    publish = Mock()
    monkeypatch.setattr(worker_tasks.process_sku, "apply_async", publish)
    request = {"asset_ids": [ids["pinduoduo"]], "instruction": "保留花纹"}
    assert client.post(f"{route}/repair-images", json=request).status_code == 202
    original = publish.call_args.kwargs["args"]
    assert client.post(f"{route}/control", json={"action": "pause"}).json()["affected_skus"] == 1
    assert not await store.start_job_item(job, sku.sku_id, repair_id=original[-1]["id"])
    assert client.post(f"{route}/control", json={"action": "resume"}).json()["affected_skus"] == 1
    assert publish.call_args.kwargs["args"] == original
    assert not await store.start_job_item(job, sku.sku_id)
    assert await store.get_asset(job, sku.sku_id, "main_image", "pinduoduo") is None
    monkeypatch.setattr(worker_tasks, "_get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(nodes, "get_image_provider", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes, "get_vector_store", Mock(return_value=None))
    monkeypatch.setattr(BaseImageWorker, "prepare_generation_context", AsyncMock(return_value=GenerationContext(input_matches=True)))
    generate = AsyncMock(return_value=AssetOutput(sku_id=sku.sku_id, output_type="main_image", platform="pinduoduo",
        file_path="/new.png", model_used="fixture", status="success"))
    monkeypatch.setattr(BaseImageWorker, "_generate_and_save", generate)
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *original))["status"] == "done"
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *original))["status"] == "skipped"
    assert [call.kwargs["platform"] for call in generate.await_args_list] == ["pinduoduo"]
    assets = client.get(route).json()["assets"]
    assert {a["file_path"] for a in assets} == {"/new.png", "/pinduoduo.png", "/amazon.png"}
    assert len({a["asset_id"] for a in assets}) == 3
    reviews = client.get(f"{route}/reviews").json()["reviews"]
    assert {r["asset_id"]: (r["decision"], r["final"]) for r in reviews} == {
        ids["amazon"]: ("approved", True), ids["pinduoduo"]: ("revise", False)}
    assert client.post(f"{route}/repair-images", json=request).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting", ["retrying", "repair_pending", "repair_retrying"])
async def test_cancel_blocks_late_retries_and_repairs(client, waiting):
    store, payload = client.store, _make_payload()
    job = await store.create_job(str(TENANT_ID), payload)
    sku = payload.skus[0].sku_id
    repair = "request" if waiting.startswith("repair") else None
    async with store.engine.begin() as conn:
        await conn.execute(update(JobItemTable).where(JobItemTable.job_id == UUID(job)).values(
            status=waiting, generation_context={"manual_repair_id": repair} if repair else {}))
    assert (await store.control_job(job, str(TENANT_ID), "cancel"))["affected_skus"] == 1
    assert not await store.start_job_item(job, sku, repair_id=repair)
    await store.mark_job_item_retrying(job, sku, "late", repair_id=repair)
    assert (await store.get_job_items(job))[0]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_worker_loss_reconciles_persisted_slots_and_leaves_live_sku_alone(client):
    store, payload = client.store, _make_payload()
    sku = payload.skus[0]
    sku.target_platforms.append("pinduoduo")
    job = await store.create_job(str(TENANT_ID), payload)
    await store.start_job(job)
    assert await store.start_job_item(job, sku.sku_id)
    existing = await store.add_asset(job_id=job, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
        output_type="main_image", platform="amazon", status=AssetStatus.success, file_path="/original.png", model_used="fixture")
    cutoff = datetime.now(timezone.utc) + timedelta(seconds=1)
    async with store.execution_lock(job, sku.sku_id) as acquired:
        assert acquired and await store.recover_interrupted_items(cutoff) == 0
    assert await store.recover_interrupted_items(cutoff) == 1
    assert await store.recover_interrupted_items(cutoff) == 0
    detail = client.get(f"/api/v1/tasks/{job}").json()
    assert detail["status"] == "partial_fail"
    assert (detail["job_items"][0]["completed_assets"], detail["job_items"][0]["failed_assets"]) == (1, 1)
    assert [(a["platform"], a["status"]) for a in detail["assets"]] == [("amazon", "success"), ("pinduoduo", "failed")]
    assert detail["assets"][0]["asset_id"] == existing


@pytest.mark.asyncio
async def test_gallery_single_image_repair_reuses_saved_model_settings(client, monkeypatch):
    store = client.store
    sku = SkuInput.model_validate({
        **_make_payload().skus[0].model_dump(),
        "product_image_url": f"/api/v1/files/uploads/{TENANT_ID}/{uuid4().hex}.png",
        "reference_mode": "none",
        "gallery_reference_asset_id": uuid4(),
        "model_preference": "female",
        "gallery_hide_model_face": True,
    })
    job = await store.create_job(str(TENANT_ID), BatchSubmitPayload(skus=[sku]))
    asset_id = await store.add_asset(
        job_id=job, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
        output_type="main_image", platform="amazon", model_used="test",
        status=AssetStatus.failed, error_msg="模特偏好匹配未通过",
    )
    await store.complete_job_item(job, sku.sku_id, completed_assets=0, failed_assets=1)
    publish = Mock()
    monkeypatch.setattr(worker_tasks.process_sku, "apply_async", publish)
    response = client.post(f"/api/v1/tasks/{job}/repair-images", json={"asset_ids": [asset_id]})
    assert response.status_code == 202, response.text
    publish.assert_called_once()
    args = publish.call_args.kwargs["args"]
    assert args[0] == job and args[2] == sku.model_dump(mode="json")
    assert args[-1]["outputs"] == {"main_image": ["amazon"]}


@pytest.mark.asyncio
async def test_repair_processes_only_the_selected_failed_image_in_place(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku = payload.skus[0]
    sku.output_types.append("detail_page")
    job_id = await store.create_job(str(TENANT_ID), payload)
    asset_ids = {}
    for output_type, platform, status in [
        ("main_image", "amazon", AssetStatus.success),
        ("detail_page", "amazon:scene", AssetStatus.success),
        ("detail_page", "amazon:feature", AssetStatus.failed),
        ("detail_page", "amazon:closeup", AssetStatus.failed),
    ]:
        asset_ids[platform] = await store.add_asset(
            job_id=job_id, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
            output_type=output_type, platform=platform, model_used="test",
            status=status, file_path=f"/{platform}.png",
        )
    await store.complete_job_item(job_id, sku.sku_id, completed_assets=2, failed_assets=2)
    publish = Mock()
    monkeypatch.setattr(worker_tasks.process_sku, "apply_async", publish)
    path = f"/api/v1/tasks/{job_id}/repair-images"

    assert client.post(path, json={"asset_ids": [asset_ids["amazon"]]}).status_code == 409
    request = {"asset_ids": [asset_ids["amazon:closeup"]], "instruction": "Focus on the seam"}
    response = client.post(path, json=request)
    assert response.status_code == 202, response.text
    assert response.json() == {"queued_images": 1, "unqueued_images": 0}
    assert client.post(path, json=request).status_code == 409
    assert publish.call_count == 1
    assert (await store.get_job(job_id))["status"] == "running"

    monkeypatch.setattr(worker_tasks, "_get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(nodes, "get_image_provider", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes, "get_vector_store", Mock(return_value=None))
    monkeypatch.setattr(
        BaseImageWorker, "prepare_generation_context",
        AsyncMock(return_value=GenerationContext(input_matches=True)),
    )
    calls = []

    async def generate(worker, **kwargs):
        variant = kwargs["variant"]
        calls.append((worker.output_type, variant, worker.repair_instruction))
        return AssetOutput(
            sku_id=sku.sku_id, output_type=worker.output_type, platform=f"amazon:{variant}",
            model_used="test", status="success", file_path=f"/repaired-{variant}.png",
        )

    monkeypatch.setattr(BaseImageWorker, "_generate_and_save", generate)
    queued = publish.call_args.kwargs["args"]
    result = await asyncio.to_thread(worker_tasks.process_sku.run, *queued)
    assert result["status"] == "partial_fail"
    assert calls == [("detail_page", "closeup", "Focus on the seam")]
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *queued))["status"] == "skipped"
    detail = client.get(f"/api/v1/tasks/{job_id}").json()
    assert detail["job_items"][0]["completed_assets"] == 3
    assert detail["job_items"][0]["failed_assets"] == 1
    assert {asset["asset_id"] for asset in detail["assets"]} >= set(asset_ids.values())
    assert client.post(path, json=request).status_code == 409
    history = client.get(f"/api/v1/tasks/{job_id}/exception-history")
    assert history.status_code == 200 and request["instruction"] not in history.text
    outcome, submitted = history.json()["items"]
    assert outcome["action"] == "task_repair_remaining" and outcome["sku_ids"] == [sku.sku_id]
    assert (outcome["completed_assets"], outcome["failed_assets"]) == (3, 1)
    assert submitted["action"] == "task_repair_requested" and submitted["requested_assets"] == 1
    assert submitted["actor_id"] is not None and submitted["repair_id"] == outcome["repair_id"]
    foreign_job = await store.create_job(str(OTHER_TENANT_ID), payload)
    assert client.get(f"/api/v1/tasks/{foreign_job}/exception-history").status_code == 404

    context = detail["job_items"][0]["generation_context"]
    first_request = queued[-1]
    first_entry, = context["repair_history"]
    assert first_request == context["repair_request"] == {
        "id": submitted["repair_id"], "outputs": {"detail_page": ["amazon:closeup"]},
        "instruction": "Focus on the seam",
    }
    first_time = first_entry["requested_at"]
    assert first_entry == {**first_request, "requested_at": first_time}
    assert datetime.fromisoformat(first_time).utcoffset() == timedelta(0)

    response = client.post(path, json={"asset_ids": [asset_ids["amazon:feature"]], "instruction": ""})
    assert response.status_code == 202, response.text
    queued = publish.call_args.kwargs["args"]
    second_request = queued[-1]
    assert second_request == {
        "id": second_request["id"], "outputs": {"detail_page": ["amazon:feature"]}, "instruction": "",
    }
    assert second_request["id"] != first_request["id"]
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *queued))["status"] == "done"
    assert calls[-1] == ("detail_page", "feature", "")
    context = client.get(f"/api/v1/tasks/{job_id}").json()["job_items"][0]["generation_context"]
    assert context["repair_request"] == second_request
    first, second = context["repair_history"]
    assert first == first_entry
    assert second == {**second_request, "requested_at": second["requested_at"]}
    assert datetime.fromisoformat(second["requested_at"]).utcoffset() == timedelta(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_is_recorded", [False, True])
async def test_repair_history_preserves_legacy_request_across_workflow_retry(
    client, previous_is_recorded,
):
    store = client.store
    payload = _make_payload()
    sku = payload.skus[0]
    job_id = await store.create_job(str(TENANT_ID), payload)
    asset_id = await store.add_asset(
        job_id=job_id, tenant_id=str(TENANT_ID), sku_id=sku.sku_id,
        output_type="main_image", platform="amazon", model_used="test", status=AssetStatus.failed,
    )
    previous_request = {
        "id": str(uuid4()), "outputs": {"main_image": ["amazon"]}, "instruction": "Keep the framing",
    }
    previous_entry = dict(previous_request)
    historical_context = {
        "manual_repair_id": previous_request["id"], "repair_request": previous_request,
        "image_attempts": [{"mode": "standard"}, {"mode": "strict"}],
    }
    if previous_is_recorded:
        previous_entry["requested_at"] = "2026-01-02T03:04:05+00:00"
        historical_context["repair_history"] = [previous_entry]
    await store.save_job_item_context(job_id, sku.sku_id, historical_context)
    await store.complete_job_item(job_id, sku.sku_id, completed_assets=0, failed_assets=1)

    next_id = str(uuid4())
    await store.reserve_image_repair(
        job_id, str(TENANT_ID), {UUID(asset_id)}, {sku.sku_id: sku}, next_id,
    )
    context = (await store.get_job_items(job_id))[0]["generation_context"]
    first, second = context["repair_history"]
    assert first == previous_entry
    assert second == {
        "id": next_id, "outputs": {"main_image": ["amazon"]}, "instruction": "",
        "requested_at": second["requested_at"],
    }
    assert context["image_attempts"] == historical_context["image_attempts"]

    serialized = GenerationContext.model_validate(context).model_dump(mode="json")
    assert serialized["repair_history"] == [first, second]
    retry = nodes.prepare_retry({"generation_context": serialized, "retry_count": 0})
    assert retry["generation_context"]["repair_history"] == [first, second]
    assert await store.start_job_item(job_id, sku.sku_id, repair_id=next_id)
    await store.mark_job_item_retrying(job_id, sku.sku_id, "transient", repair_id=next_id)
    assert (await store.get_job_items(job_id))[0]["status"] == "repair_retrying"
    assert await store.start_job_item(job_id, sku.sku_id, repair_id=next_id)
    fresh_context = GenerationContext(retry_count=1).model_dump(mode="json")
    await store.save_job_item_context(job_id, sku.sku_id, fresh_context)
    await store.complete_image_repair(job_id, sku.sku_id, next_id)
    persisted = (await store.get_job_items(job_id))[0]["generation_context"]
    assert persisted["repair_history"] == [first, second]
    assert persisted["repair_request"] == context["repair_request"]
    assert persisted["retry_count"] == 1


@pytest.mark.asyncio
async def test_missing_selected_photo_is_reported_and_can_be_restored_in_place(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku = SkuInput.model_validate({
        **payload.skus[0].model_dump(),
        "product_image_url": "/api/v1/files/front.png",
        "output_types": ["detail_page"],
        "product_photos": {"front": "/api/v1/files/front.png", "back": "/api/v1/files/back.png"},
        "slot_product_photos": {"detail_page:amazon:feature": ["back"], "detail_page:amazon:closeup": ["front"]},
        "skipped_image_slots": ["detail_page:amazon:scene"],
    })
    payload.skus = [sku]
    job_id = await store.create_job(str(TENANT_ID), payload)
    route = f"/api/v1/tasks/{job_id}"
    buffer = BytesIO()
    Image.new("RGB", (24, 24), "red").save(buffer, format="PNG")
    image = buffer.getvalue()
    photos = {"front.png": image}
    storage = AsyncMock()
    storage.get_internal.side_effect = photos.get
    storage.save_asset.side_effect = ["/saved-closeup.png", "/saved-feature.png"]
    generate = AsyncMock(return_value=image)
    publish = Mock()
    monkeypatch.setattr("mediaforge.db.get_engine", lambda: store.engine)
    monkeypatch.setattr("mediaforge.db.get_redis", AsyncMock(return_value=store.redis))
    monkeypatch.setattr("mediaforge.storage.get_storage", lambda: storage)
    monkeypatch.setattr("mediaforge.workers.image.base.get_storage", lambda: storage)
    monkeypatch.setattr(worker_tasks, "_get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(worker_tasks.process_sku, "apply_async", publish)
    monkeypatch.setattr(nodes, "get_image_provider", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes, "get_vector_store", Mock(return_value=None))
    monkeypatch.setattr(nodes.OpenRouterClient, "generate_image", generate)
    monkeypatch.setattr(BaseImageWorker, "_validate_generated_image", AsyncMock(return_value={"passed": True}))
    monkeypatch.setattr(BaseImageWorker, "prepare_generation_context", AsyncMock(return_value=GenerationContext(
        product_image_path=sku.product_image_url, input_matches=True,
    )))

    result = await asyncio.to_thread(
        worker_tasks.process_sku.run, job_id, str(TENANT_ID), sku.model_dump(mode="json"), "fast", "fast",
    )
    assert result["status"] == "partial_fail"
    detail = client.get(route).json()
    assets = {asset["platform"]: asset for asset in detail["assets"]}
    failed, succeeded = assets["amazon:feature"], assets["amazon:closeup"]
    assert failed["status"] == "failed"
    assert "背面照片无法读取" in failed["error_msg"]
    assert succeeded["status"] == "success"
    issues = client.get("/api/v1/tasks/exceptions").json()["items"]
    assert [(issue["job_id"], issue["sku_id"], issue["code"]) for issue in issues] == [
        (job_id, sku.sku_id, "original_missing"),
    ]
    context = (await store.get_job_items(job_id))[0]["generation_context"]
    assert [(attempt["platform"], attempt["image_calls"]) for attempt in context["image_attempts"]] == [
        ("amazon:feature", 0), ("amazon:closeup", 1),
    ]
    assert context["repair_history"] == []
    assert generate.await_count == 1

    photos["back.png"] = image
    response = client.post(f"{route}/repair-images", json={"asset_ids": [failed["asset_id"]]})
    assert response.status_code == 202, response.text
    queued = publish.call_args.kwargs["args"]
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *queued))["status"] == "done"
    assert (await asyncio.to_thread(worker_tasks.process_sku.run, *queued))["status"] == "skipped"
    detail = client.get(route).json()
    assert detail["job_items"][0]["completed_assets"] == 2
    assert detail["job_items"][0]["failed_assets"] == 0
    assert [asset for asset in detail["assets"] if asset["platform"] == "amazon:closeup"] == [succeeded]
    assert generate.await_count == 2
    assert client.get("/api/v1/tasks/exceptions").json()["items"] == []
    history = client.get(f"{route}/exception-history").json()["items"]
    assert [entry["action"] for entry in history] == ["task_repair_completed", "task_repair_requested"]
    assert history[0]["sku_ids"] == [sku.sku_id]
    assert (history[0]["completed_assets"], history[0]["failed_assets"]) == (2, 0)
    diagnostics = client.get(f"{route}/diagnostics")
    assert diagnostics.status_code == 200
    assert [entry["action"] for entry in diagnostics.json()["actions"]] == [item["action"] for item in history]
    assert "背面照片" not in diagnostics.text


@pytest.mark.asyncio
async def test_repair_queue_failure_restores_terminal_counts_and_can_be_retried(client, monkeypatch):
    store = client.store
    payload = _make_payload()
    sku_id = payload.skus[0].sku_id
    job_id = await store.create_job(str(TENANT_ID), payload)
    asset_id = await store.add_asset(
        job_id=job_id, tenant_id=str(TENANT_ID), sku_id=sku_id,
        output_type="main_image", platform="amazon", model_used="test", status=AssetStatus.failed,
    )
    await store.complete_job_item(job_id, sku_id, completed_assets=0, failed_assets=1)
    publish = Mock(side_effect=OperationalError("Queue unavailable"))
    monkeypatch.setattr(worker_tasks.process_sku, "apply_async", publish)

    path = f"/api/v1/tasks/{job_id}/repair-images"
    request = {"asset_ids": [asset_id]}
    assert client.post(path, json=request).status_code == 503
    assert (await store.get_job(job_id))["status"] == "failed"
    assert (await store.get_job_items(job_id))[0]["failed_assets"] == 1
    publish.side_effect = None
    assert client.post(path, json=request).status_code == 202
    assert not await store.start_job_item(job_id, sku_id, repair_id="stale")
    pending = (await store.get_job_items(job_id))[0]
    await store.fail_unqueued_image_repair(job_id, sku_id, "stale")
    await store.complete_image_repair(job_id, sku_id, "stale")
    assert (await store.get_job_items(job_id))[0]["status"] == pending["status"] == "repair_pending"
    latest, outcome, submitted = client.get(f"/api/v1/tasks/{job_id}/exception-history").json()["items"]
    assert latest["action"] == submitted["action"] == "task_repair_requested"
    assert outcome["action"] == "task_repair_queue_failed" and outcome["failed_assets"] == 1
    assert outcome["repair_id"] == submitted["repair_id"] != latest["repair_id"]
    assert [(entry["id"], entry["instruction"]) for entry in pending["generation_context"]["repair_history"]] == [
        (submitted["repair_id"], ""), (latest["repair_id"], ""),
    ]


@pytest.mark.asyncio
async def test_list_tasks_requires_auth():
    """No dependency overrides -> real auth gate kicks in and returns 401."""
    response = TestClient(app).get("/api/v1/tasks")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_list_tasks_returns_jobs_for_tenant(client):
    store = client.store
    payload = _make_payload()
    payload.skus.append(payload.skus[0].model_copy(update={
        "sku_id": "SKU-002", "target_platforms": ["amazon", "pinduoduo"],
    }))
    auth_job_ids = []
    for _ in range(3):
        job_id = await store.create_job(tenant_id=str(TENANT_ID), payload=payload)
        auth_job_ids.append(job_id)
        await asyncio.sleep(0.01)

    for _ in range(2):
        await store.create_job(tenant_id=str(OTHER_TENANT_ID), payload=payload)

    response = client.get("/api/v1/tasks", headers={"X-Api-Key": "test-api-key-pro"})
    assert response.status_code == 200
    data = response.json()
    jobs = data["jobs"]
    assert isinstance(jobs, list)
    assert len(jobs) == 3
    assert {job["job_id"] for job in jobs} == set(auth_job_ids)

    timestamps = [datetime.fromisoformat(job["created_at"]) for job in jobs]
    assert all(timestamps[i] >= timestamps[i + 1] for i in range(len(timestamps) - 1))

    for job in jobs:
        assert job["status"] == "pending"
        assert job["total_skus"] == 2
        assert job["done_skus"] == 0
        assert job["platforms"] == ["amazon", "pinduoduo"]
        assert "input_data" not in job
        assert datetime.fromisoformat(job["created_at"])


@pytest.mark.asyncio
async def test_list_tasks_limit_is_respected(client):
    store = client.store
    payload = _make_payload()
    for _ in range(3):
        await store.create_job(tenant_id=str(TENANT_ID), payload=payload)
        await asyncio.sleep(0.01)

    response = client.get(
        "/api/v1/tasks?limit=2", headers={"X-Api-Key": "test-api-key-pro"}
    )
    assert response.status_code == 200
    assert len(response.json()["jobs"]) == 2


@pytest.mark.asyncio
async def test_list_tasks_limit_above_max_returns_422(client):
    response = client.get(
        "/api/v1/tasks?limit=101", headers={"X-Api-Key": "test-api-key-pro"}
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_list_tasks_invalid_tenant_id_returns_400(client):
    class _BadStore:
        async def list_jobs_for_tenant(self, *a, **kw):
            raise ValueError("bad tenant id")

    invalid_tenant = Tenant(
        tenant_id=UUID("00000000-0000-0000-0000-000000000099"),
        name="Bad Tenant",
        api_key_hash="",
        plan=TenantPlan.pro,
    )

    async def override_invalid_tenant(_principal=Depends(lambda: None)):
        return invalid_tenant

    app.dependency_overrides[get_tenant_only] = override_invalid_tenant
    app.dependency_overrides[get_job_store] = lambda: _BadStore()
    try:
        response = client.get("/api/v1/tasks", headers={"X-Api-Key": "test-api-key-pro"})
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid tenant ID"
    finally:
        app.dependency_overrides.clear()

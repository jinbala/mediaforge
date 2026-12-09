from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert

from mediaforge.db import style_unify_store
from mediaforge.db.recolor_store import request_hash
from mediaforge.db.style_unify_store import StyleUnifyStore
from mediaforge.db.tables import (
    AssetReviewTable, AssetTable, GalleryFolderTable, GalleryTrashItemTable, GalleryUploadTable,
    JobTable, now_utc,
)
from mediaforge.gateway import dependencies
from mediaforge.gateway.routers import style_unify
from mediaforge.models.tenant import Tenant, TenantPlan
from mediaforge.models.user import User
from mediaforge.orchestrator import style_unify_tasks


async def test_style_api_validates_sources_and_runs_only_after_trial(db_engine, monkeypatch):
    tenant = Tenant(tenant_id=uuid4(), name="test", plan=TenantPlan.pro)
    user = User(user_id=uuid4(), tenant_id=tenant.tenant_id, email="style@example.test")
    store = StyleUnifyStore(db_engine)
    job_a, job_b = uuid4(), uuid4()
    ref, trial, remaining = uuid4(), uuid4(), uuid4()
    folder, foreign_folder = uuid4(), uuid4()
    async with db_engine.begin() as conn:
        await conn.execute(insert(GalleryFolderTable.__table__), [
            {"id": folder, "tenant_id": tenant.tenant_id, "name": "Here", "created_at": now_utc()},
            {"id": foreign_folder, "tenant_id": uuid4(), "name": "Other", "created_at": now_utc()},
        ])
        for job_id in (job_a, job_b):
            await conn.execute(insert(JobTable.__table__).values(
                job_id=job_id, tenant_id=tenant.tenant_id, status="done", source="batch",
                total_skus=1, done_skus=1, input_data={},
            ))
        for asset_id, job_id in ((ref, job_a), (trial, job_a), (remaining, job_b)):
            await conn.execute(insert(AssetTable.__table__).values(
                asset_id=asset_id, tenant_id=tenant.tenant_id, job_id=job_id,
                status="failed" if asset_id == remaining else "success",
                sku_id="540", output_type="main_image", platform="temu",
                model_used="test-model",
                file_path=f"/api/v1/files/assets/{tenant.tenant_id}/{job_id}/{asset_id}.png",
            ))
        await conn.execute(insert(AssetReviewTable.__table__).values(
            asset_id=remaining, decision="approved", reasons=[],
            note="人工通过机器质检失败素材", final=True, reviewer_id=user.user_id, updated_at=now_utc(),
        ))
        uploaded_reference = uuid4()
        uploaded_key = f"gallery/uploads/{tenant.tenant_id}/{uuid4()}.png"
        await conn.execute(insert(GalleryUploadTable.__table__).values(
            id=uploaded_reference, tenant_id=tenant.tenant_id, object_key=uploaded_key,
            original_name="style-reference.png", created_at=now_utc(),
        ))

    storage = SimpleNamespace(public_base_url="/api/v1/files")
    monkeypatch.setattr(style_unify, "get_storage", lambda: storage)
    app = FastAPI()
    app.include_router(style_unify.router)
    app.dependency_overrides[style_unify.get_style_store] = lambda: store
    app.dependency_overrides[dependencies.get_current_principal] = lambda: (user, tenant)

    request = {
        "sku_id": "540", "reference_asset_id": str(ref),
        "target_asset_ids": [str(trial), str(remaining)], "trial_asset_id": str(trial),
        "requirements": "用原款圆抽绳",
    }
    headers = {"Idempotency-Key": str(uuid4())}
    prefix = "/api/v1/style-unify/jobs"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post(prefix, json=request, headers=headers)
        assert denied.status_code == 422 and "跨任务" in denied.text
        request["confirm_same_product"] = True
        forbidden_upload = {
            **request, "reference_upload_url": f"/api/v1/files/uploads/{uuid4()}/a.png",
        }
        del forbidden_upload["reference_asset_id"]
        denied = await client.post(prefix, json=forbidden_upload, headers=headers)
        assert denied.status_code == 422

        response = await client.post(prefix, json=request, headers=headers)
        assert response.status_code == 201, response.text
        job = response.json()
        uploaded_reference_url = f"/api/v1/files/{uploaded_key}"
        uploaded_request = {**request, "reference_upload_url": uploaded_reference_url}
        del uploaded_request["reference_asset_id"]
        uploaded_response = await client.post(
            prefix, json=uploaded_request, headers={"Idempotency-Key": str(uuid4())},
        )
        assert uploaded_response.status_code == 201, uploaded_response.text
        async with db_engine.begin() as conn:
            await conn.execute(insert(GalleryTrashItemTable.__table__).values(
                tenant_id=tenant.tenant_id, kind="uploaded", image_id=uploaded_reference,
                deleted_at=now_utc(),
            ))
        trashed_reference = await client.post(
            prefix, json=uploaded_request, headers={"Idempotency-Key": str(uuid4())},
        )
        assert trashed_reference.status_code == 422
        job_path = f"{prefix}/{job['id']}"
        job_id = (await store.recover_queue())[0][0]
        assert job["id"] == str(job_id)
        assert job["folder_id"] is None
        legacy_digest = request_hash({**request, "reference_upload_url": None})
        prior = await store.submission(tenant.tenant_id, headers["Idempotency-Key"], legacy_digest)
        assert prior is not None and prior["id"] == job_id
        assert [item["status"] for item in job["items"]] == ["queued", "waiting"]
        assert [item["attempt"] for item in job["items"]] == [1, 0]
        assert (await client.post(prefix, json=request, headers=headers)).json() == job
        replay = await client.post(prefix, json={**request, "folder_id": None}, headers=headers)
        assert replay.status_code == 201 and replay.json() == job
        conflict = await client.post(
            prefix, json={**request, "folder_id": str(folder)}, headers=headers,
        )
        assert conflict.status_code == 409
        assert (await client.post(f"{job_path}/run")).status_code == 409

        async def edit(
            tenant_id, job_id, asset_id, attempt, snapshot, *, instruction=None, edit_base_key=None,
        ):
            assert tenant_id == tenant.tenant_id and asset_id == str(trial) and attempt == 1
            assert snapshot["requirements"] == request["requirements"]
            assert instruction is None and edit_base_key is None
            return {"status": "ready", "result_key": f"assets/{tenant_id}/style-unify/trial.png"}

        monkeypatch.setattr(style_unify_tasks, "edit_item", edit)
        await style_unify_tasks._process(store, job_id, str(trial), 1)
        approved = await client.post(f"{job_path}/approve-trial")
        assert approved.status_code == 200 and approved.json()["trial_approved"] is True
        assert approved.json()["trial_review"]["reviewer_id"] == str(user.user_id)
        batch = await client.post(f"{job_path}/run")
        assert [item["status"] for item in batch.json()["items"]] == ["ready", "queued"]
        assert (await client.get(prefix)).json() == {"items": [batch.json()], "has_more": False}

        folder_headers = {"Idempotency-Key": str(uuid4())}
        for unavailable in (foreign_folder, uuid4()):
            denied = await client.post(
                prefix, json={**request, "folder_id": str(unavailable)}, headers=folder_headers,
            )
            assert denied.status_code == 404

        filed_request = {**request, "folder_id": str(folder)}
        filed = await client.post(prefix, json=filed_request, headers=folder_headers)
        assert filed.status_code == 201, filed.text
        filed_job = filed.json()
        assert filed_job["folder_id"] == str(folder)
        replay = await client.post(prefix, json=filed_request, headers=folder_headers)
        assert replay.status_code == 201 and replay.json() == filed_job
        assert (await client.get(f"{prefix}/{filed_job['id']}")).json() == filed_job
        assert (await client.post(prefix, json=request, headers=folder_headers)).status_code == 409
        move = await client.put(
            f"{prefix}/folders", json={"folder_id": None, "job_ids": [filed_job["id"]]},
        )
        assert move.status_code == 200 and move.json() == {"moved": 1}
        replay = await client.post(prefix, json=filed_request, headers=folder_headers)
        assert replay.status_code == 201 and replay.json() == {**filed_job, "folder_id": None}


async def test_style_api_reviews_and_retries_current_attempt_with_tenant_roles(db_engine):
    tenant = Tenant(tenant_id=uuid4(), name="test", plan=TenantPlan.pro)
    operator = User(
        user_id=uuid4(), tenant_id=tenant.tenant_id, email="operator@example.test", role="operator",
    )
    reviewer = User(
        user_id=uuid4(), tenant_id=tenant.tenant_id, email="reviewer@example.test", role="reviewer",
    )
    other_tenant = Tenant(tenant_id=uuid4(), name="other", plan=TenantPlan.pro)
    other = User(user_id=uuid4(), tenant_id=other_tenant.tenant_id, email="other@example.test")
    principal = (reviewer, tenant)
    store = StyleUnifyStore(db_engine)
    trial, remaining = str(uuid4()), str(uuid4())
    snapshot = {
        "trial_asset_id": trial, "sku_id": "540", "requirements": "用原款圆抽绳",
        "reference_url": "/api/v1/files/reference.png",
        "items": [
            {"asset_id": asset, "source_url": f"/api/v1/files/{asset}.png"}
            for asset in (trial, remaining)
        ],
    }
    row = await store.create(tenant.tenant_id, operator.user_id, uuid4(), "a" * 64, snapshot)
    job_id = row["id"]
    assert await store.claim(job_id, trial, 1)
    first_key = f"assets/{tenant.tenant_id}/style-unify/{job_id}/{trial}-1.png"
    checks = {"details_match": None, "original_scene_preserved": True, "issues": ["抽绳不清楚"]}
    assert await store.finish(
        job_id, trial, 1, status="review_required", result_key=first_key, checks=checks,
    )

    app = FastAPI()
    app.include_router(style_unify.router)
    app.dependency_overrides[style_unify.get_style_store] = lambda: store
    app.dependency_overrides[dependencies.get_current_principal] = lambda: principal
    job_path = f"/api/v1/style-unify/jobs/{job_id}"
    approve_path, retry_path = f"{job_path}/approve-trial", f"{job_path}/items/{trial}/retry"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(approve_path)).status_code == 409
        missing_note = await client.post(approve_path, json={"attempt": 1, "note": "   "})
        assert missing_note.status_code == 422
        stale = await client.post(approve_path, json={"attempt": 2, "note": "版本不符"})
        assert stale.status_code == 409
        approved = await client.post(approve_path, json={"attempt": 1, "note": " 已人工核查 "})
        assert approved.status_code == 200, approved.text
        view = approved.json()
        assert view["trial_approved"] is True
        assert view["items"][0]["status"] == "review_required"
        assert view["items"][0]["checks"] == checks
        review = view["trial_review"]
        assert (review["attempt"], review["note"], review["reviewer_id"]) == (
            1, "已人工核查", str(reviewer.user_id),
        )
        assert datetime.fromisoformat(review["reviewed_at"]).utcoffset() is not None
        assert (await client.post(retry_path, json={"attempt": 1})).status_code == 403
        assert (await client.post(f"{job_path}/run")).status_code == 403

        principal = (other, other_tenant)
        assert (await client.get(job_path)).status_code == 404
        hidden = await client.post(approve_path, json={"attempt": 1, "note": "核查"})
        assert hidden.status_code == 404
        assert (await client.post(retry_path, json={"attempt": 1})).status_code == 404

        principal = (operator, tenant)
        for invalid in ({}, {"attempt": True}, {"attempt": "1"}):
            assert (await client.post(retry_path, json=invalid)).status_code == 422
        retried = await client.post(retry_path, json={"attempt": 1, "instruction": " 补清抽绳 "})
        assert retried.status_code == 200, retried.text
        view = retried.json()
        assert view["trial_approved"] is False and "trial_review" not in view
        item = view["items"][0]
        assert (item["status"], item["attempt"], item["instruction"]) == ("queued", 2, "补清抽绳")
        assert item["result_url"] is None
        assert item["history"] == [{
            "attempt": 1, "instruction": "", "result_url": f"/api/v1/files/{first_key}",
            "status": "review_required",
        }]
        assert (await client.post(f"{job_path}/run")).status_code == 409

        assert await store.claim(job_id, trial, 2)
        second_key = f"assets/{tenant.tenant_id}/style-unify/{job_id}/{trial}-2.png"
        assert await store.finish(job_id, trial, 2, status="ready", result_key=second_key)
        assert (await client.post(retry_path)).status_code == 409
        assert (await client.post(retry_path, json={"attempt": 1})).status_code == 409
        assert (await client.post(approve_path, json={"attempt": 1})).status_code == 409
        assert (await client.post(approve_path, json={"attempt": 2})).status_code == 200
        batch = await client.post(f"{job_path}/run")
        assert batch.status_code == 200, batch.text
        assert batch.json()["items"][1]["status"] == "queued"
        next_retry = await client.post(retry_path, json={"attempt": 2, "instruction": "再调一点"})
        assert next_retry.status_code == 200, next_retry.text
        assert next_retry.json()["items"][0]["history"][-1] == {
            "attempt": 2, "instruction": "补清抽绳", "result_url": f"/api/v1/files/{second_key}",
            "status": "ready",
        }


async def test_style_folder_filters_and_atomic_moves_are_workspace_scoped(db_engine, monkeypatch):
    tenant = Tenant(tenant_id=uuid4(), name="test", plan=TenantPlan.pro)
    other_tenant = Tenant(tenant_id=uuid4(), name="other", plan=TenantPlan.pro)
    operator = User(
        user_id=uuid4(), tenant_id=tenant.tenant_id, email="operator@example.test", role="operator",
    )
    reviewer = operator.model_copy(update={"user_id": uuid4(), "role": "reviewer"})
    other = User(user_id=uuid4(), tenant_id=other_tenant.tenant_id, email="other@example.test")
    principal = (operator, tenant)
    store = StyleUnifyStore(db_engine)
    folder, foreign_folder = uuid4(), uuid4()
    async with db_engine.begin() as conn:
        await conn.execute(insert(GalleryFolderTable.__table__), [
            {"id": folder, "tenant_id": tenant.tenant_id, "name": "Here", "created_at": now_utc()},
            {
                "id": foreign_folder, "tenant_id": other_tenant.tenant_id,
                "name": "Other", "created_at": now_utc(),
            },
        ])
    trial = str(uuid4())
    snapshot = {
        "trial_asset_id": trial, "sku_id": "540", "requirements": "",
        "reference_url": "/api/v1/files/reference.png",
        "items": [{"asset_id": trial, "source_url": "/api/v1/files/source.png"}],
    }

    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(style_unify_store, "now_utc", lambda: now)

    async def seed(user, folder_id):
        nonlocal now
        now += timedelta(seconds=1)
        row = await store.create(
            user.tenant_id, user.user_id, uuid4(), "a" * 64, snapshot, folder_id=folder_id,
        )
        return str(row["id"])

    first = await seed(operator, folder)
    second = await seed(operator, folder)
    unfiled = await seed(operator, None)
    foreign = await seed(other, foreign_folder)

    app = FastAPI()
    app.include_router(style_unify.router)
    app.dependency_overrides[style_unify.get_style_store] = lambda: store
    app.dependency_overrides[dependencies.get_current_principal] = lambda: principal
    prefix = "/api/v1/style-unify/jobs"
    move_path = f"{prefix}/folders"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def listed(**params):
            response = await client.get(prefix, params=params)
            assert response.status_code == 200, response.text
            page = response.json()
            return [item["id"] for item in page["items"]], page["has_more"]

        assert await listed() == await listed(folder="all") == ([unfiled, second, first], False)
        assert await listed(folder=str(folder), limit=1) == ([second], True)
        assert await listed(folder=str(folder), limit=1, offset=1) == ([first], False)
        assert await listed(folder="unfiled") == ([unfiled], False)
        assert await listed(folder=str(foreign_folder)) == ([], False)
        assert (await client.get(prefix, params={"folder": "invalid"})).status_code == 422

        to_folder = {"folder_id": str(folder), "job_ids": [unfiled, unfiled, second]}
        principal = (reviewer, tenant)
        assert (await client.put(move_path, json=to_folder)).status_code == 403
        principal = (operator, tenant)
        assert (await client.put(move_path, json={"job_ids": [unfiled]})).status_code == 422
        oversized = {"folder_id": None, "job_ids": [unfiled] * 101}
        assert (await client.put(move_path, json=oversized)).status_code == 422
        for unavailable in (foreign, str(uuid4())):
            mixed = {"folder_id": str(folder), "job_ids": [unfiled, unavailable]}
            assert (await client.put(move_path, json=mixed)).status_code == 404
        for unavailable in (foreign_folder, uuid4()):
            destination = {"folder_id": str(unavailable), "job_ids": [first]}
            assert (await client.put(move_path, json=destination)).status_code == 404
        assert await listed(folder="unfiled") == ([unfiled], False)
        assert await listed(folder=str(folder)) == ([second, first], False)

        moved = await client.put(move_path, json=to_folder)
        assert moved.status_code == 200 and moved.json() == {"moved": 1}
        assert (await client.put(move_path, json=to_folder)).json() == {"moved": 0}
        assert await listed(folder=str(folder)) == ([unfiled, second, first], False)
        to_unfiled = {"folder_id": None, "job_ids": [first, unfiled, unfiled]}
        moved = await client.put(move_path, json=to_unfiled)
        assert moved.status_code == 200 and moved.json() == {"moved": 2}
        assert await listed(folder="unfiled") == ([unfiled, first], False)
        assert await listed(folder=str(folder)) == ([second], False)

        principal = (other, other_tenant)
        assert await listed(folder=str(foreign_folder)) == ([foreign], False)

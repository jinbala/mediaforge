import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from mediaforge.db import style_unify_store
from mediaforge.db.style_unify_store import LEASE, StyleUnifyError, StyleUnifyStore

DIGEST = "a" * 64


@pytest.fixture
def snapshot():
    items = [
        {
            "asset_id": str(uuid4()),
            "source_url": f"https://example.com/asset-{index}.png",
            "source_key": f"assets/{index}.png",
        }
        for index in range(4)
    ]
    return {
        "sku_id": "SKU-1",
        "reference_url": "https://example.com/reference.png",
        "reference_key": "assets/reference.png",
        "requirements": "保留商品细节和原场景",
        "trial_asset_id": items[0]["asset_id"],
        "items": items,
    }


async def test_trial_must_pass_and_be_approved_before_queueing_remaining(db_engine, snapshot):
    store = StyleUnifyStore(db_engine)
    tenant_id = uuid4()
    job = await store.create(tenant_id, uuid4(), uuid4(), DIGEST, snapshot)
    job_id = job["id"]
    trial = snapshot["trial_asset_id"]
    rest = [item["asset_id"] for item in snapshot["items"][1:]]

    assert job["state"] == {
        "trial_approved": False,
        "items": {
            trial: {"status": "queued", "attempt": 1},
            **{asset_id: {"status": "waiting", "attempt": 0} for asset_id in rest},
        },
    }
    assert job["active"] is True
    assert await store.recover_queue() == [(job_id, trial, 1)]
    assert await store.claim(job_id, rest[0], 0) is None
    with pytest.raises(StyleUnifyError) as waiting:
        await store.retry(tenant_id, job_id, rest[0])
    assert waiting.value.status == 409

    assert await store.claim(job_id, trial, 1) is not None
    assert await store.finish(job_id, trial, 1, status="failed", error="生成失败")
    assert (await store.get(tenant_id, job_id))["active"] is False
    assert await store.recover_queue() == []
    for action in (store.approve_trial, store.run_remaining):
        with pytest.raises(StyleUnifyError) as denied:
            await action(tenant_id, job_id)
        assert denied.value.status == 409

    await store.retry(tenant_id, job_id, trial)
    assert await store.claim(job_id, trial, 2) is not None
    assert await store.finish(job_id, trial, 2, status="ready", result_key="outputs/trial.png")
    with pytest.raises(StyleUnifyError) as not_approved:
        await store.run_remaining(tenant_id, job_id)
    assert not_approved.value.status == 409
    approved = await store.approve_trial(tenant_id, job_id)
    assert approved["state"]["trial_approved"] is True
    assert approved["active"] is False
    assert await store.recover_queue() == []

    queued = await store.run_remaining(tenant_id, job_id)
    assert queued["state"]["items"][trial] == {
        "status": "ready",
        "attempt": 2,
        "result_key": "outputs/trial.png",
        "history": [{"status": "failed", "attempt": 1, "error": "生成失败"}],
    }
    assert queued["active"] is True
    assert set(await store.recover_queue()) == {(job_id, asset_id, 1) for asset_id in rest}
    with pytest.raises(StyleUnifyError) as nothing_waiting:
        await store.run_remaining(tenant_id, job_id)
    assert nothing_waiting.value.status == 409

    claims = await asyncio.gather(*(store.claim(job_id, asset_id, 1) for asset_id in rest[:2]))
    assert all(claim is not None for claim in claims)
    finished = await asyncio.gather(
        *(store.finish(job_id, asset_id, 1, status="failed") for asset_id in rest[:2])
    )
    assert finished == [True, True]
    items = (await store.get(tenant_id, job_id))["state"]["items"]
    assert [items[asset_id]["status"] for asset_id in rest] == ["failed", "failed", "queued"]


async def test_concurrent_idempotent_creation_keeps_one_job(db_engine, snapshot):
    store = StyleUnifyStore(db_engine)
    tenant_id, user_id, key = uuid4(), uuid4(), uuid4()
    assert await store.submission(tenant_id, key, DIGEST) is None
    results = await asyncio.gather(
        store.create(tenant_id, user_id, key, DIGEST, snapshot),
        StyleUnifyStore(db_engine).create(tenant_id, user_id, key, DIGEST, snapshot),
    )
    assert results[0]["id"] == results[1]["id"]
    job_id = results[0]["id"]
    assert [row["id"] for row in await store.list_jobs(tenant_id, 0, 10)] == [job_id]
    assert await store.recover_queue() == [(job_id, snapshot["trial_asset_id"], 1)]
    assert (await store.submission(tenant_id, key, DIGEST))["snapshot"] == snapshot

    with pytest.raises(StyleUnifyError) as lookup_conflict:
        await store.submission(tenant_id, key, "b" * 64)
    assert lookup_conflict.value.status == 409
    with pytest.raises(StyleUnifyError) as insert_conflict:
        await store.create(tenant_id, user_id, key, "b" * 64, snapshot)
    assert insert_conflict.value.status == 409


async def test_duplicate_delivery_and_stale_finish_cannot_overwrite_retry(db_engine, snapshot):
    store = StyleUnifyStore(db_engine)
    tenant_id, user_id = uuid4(), uuid4()
    job_id = (await store.create(tenant_id, user_id, uuid4(), DIGEST, snapshot))["id"]
    trial = snapshot["trial_asset_id"]
    message = (job_id, trial, 1)
    claims = await asyncio.gather(
        store.claim(*message), StyleUnifyStore(db_engine).claim(*message)
    )
    assert [claim for claim in claims if claim is not None] == [
        {
            "job_id": job_id,
            "tenant_id": tenant_id,
            "created_by": user_id,
            "asset_id": trial,
            "attempt": 1,
            "instruction": None,
            "edit_base_key": None,
            "snapshot": snapshot,
            "item": snapshot["items"][0],
        }
    ]
    assert await store.recover_queue() == []

    checks = {"details_match": None, "original_scene_preserved": False, "issues": ["背景不同"]}
    assert await store.finish(
        *message, status="review_required", result_key="outputs/review.png", checks=checks
    )
    row = await store.get(tenant_id, job_id)
    assert row["state"]["items"][trial] == {
        "status": "review_required",
        "attempt": 1,
        "result_key": "outputs/review.png",
        "checks": checks,
    }
    with pytest.raises(StyleUnifyError) as needs_review:
        await store.approve_trial(tenant_id, job_id)
    assert needs_review.value.status == 409

    retry = await store.retry(tenant_id, job_id, trial)
    history = [row["state"]["items"][trial]]
    assert retry["state"]["items"][trial] == {
        "status": "queued", "attempt": 2, "history": history,
    }
    with pytest.raises(StyleUnifyError) as duplicate_retry:
        await store.retry(tenant_id, job_id, trial)
    assert duplicate_retry.value.status == 409
    assert await store.claim(*message) is None
    claim = await store.claim(job_id, trial, 2)
    assert claim["edit_base_key"] == "outputs/review.png"
    assert claim["instruction"] is None
    assert not await store.finish(*message, status="failed", error="stale")
    assert await store.finish(job_id, trial, 2, status="ready", result_key="outputs/retry.png")
    assert not await store.finish(job_id, trial, 2, status="failed", error="duplicate")
    assert (await store.get(tenant_id, job_id))["state"]["items"][trial] == {
        "status": "ready",
        "attempt": 2,
        "result_key": "outputs/retry.png",
        "history": history,
    }


async def test_trial_review_is_versioned_and_retry_keeps_submitted_batch_items(
    db_engine, snapshot, monkeypatch,
):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(style_unify_store, "now_utc", lambda: now)
    store = StyleUnifyStore(db_engine)
    tenant_id, reviewer_id = uuid4(), uuid4()
    job_id = (await store.create(tenant_id, uuid4(), uuid4(), DIGEST, snapshot))["id"]
    trial, *rest = (item["asset_id"] for item in snapshot["items"])

    assert await store.claim(job_id, trial, 1)
    checks = {"details_match": False, "original_scene_preserved": True, "issues": ["抽绳太扁"]}
    assert await store.finish(
        job_id, trial, 1, status="review_required", result_key="outputs/one.png", checks=checks,
    )
    with pytest.raises(StyleUnifyError) as missing_note:
        await store.approve_trial(tenant_id, job_id, attempt=1, note=" \n", reviewer_id=reviewer_id)
    assert missing_note.value.status == 422

    approved = await store.approve_trial(
        tenant_id, job_id, attempt=1, note=" 人工核对通过 ", reviewer_id=reviewer_id,
    )
    review = {
        "attempt": 1, "note": "人工核对通过", "reviewed_at": now.isoformat(),
        "reviewer_id": str(reviewer_id),
    }
    assert approved["state"]["trial_review"] == review
    now += timedelta(minutes=1)
    repeated = await store.approve_trial(
        tenant_id, job_id, attempt=1, note="另一条备注", reviewer_id=uuid4(),
    )
    assert repeated["state"]["trial_review"] == review

    retried = await store.retry(tenant_id, job_id, trial, attempt=1, instruction=" 修圆绳 ")
    state = retried["state"]
    assert state["trial_approved"] is False and "trial_review" not in state
    assert state["items"][trial]["history"] == [{
        "attempt": 1, "status": "review_required", "checks": checks,
        "result_key": "outputs/one.png", "trial_review": review,
    }]
    with pytest.raises(StyleUnifyError, match="当前版本"):
        await store.run_remaining(tenant_id, job_id)
    assert all(state["items"][asset]["status"] == "waiting" for asset in rest)
    claim = await store.claim(job_id, trial, 2)
    assert (claim["instruction"], claim["edit_base_key"]) == ("修圆绳", "outputs/one.png")
    assert await store.finish(
        job_id, trial, 2, status="review_required", result_key="outputs/two.png",
    )
    with pytest.raises(StyleUnifyError, match="版本已更新"):
        await store.approve_trial(
            tenant_id, job_id, attempt=1, note="过期", reviewer_id=reviewer_id,
        )
    await store.approve_trial(tenant_id, job_id, attempt=2, note="已核查", reviewer_id=reviewer_id)
    await store.run_remaining(tenant_id, job_id)
    assert await store.claim(job_id, rest[0], 1)
    assert await store.finish(job_id, rest[0], 1, status="ready", result_key="outputs/rest.png")
    before = (await store.get(tenant_id, job_id))["state"]["items"]

    retry_results = await asyncio.gather(
        store.retry(tenant_id, job_id, trial, attempt=2, instruction="继续微调"),
        StyleUnifyStore(db_engine).retry(
            tenant_id, job_id, trial, attempt=2, instruction="继续微调",
        ),
        return_exceptions=True,
    )
    conflict = [result for result in retry_results if isinstance(result, StyleUnifyError)]
    assert len(conflict) == 1 and conflict[0].status == 409
    after = (await store.get(tenant_id, job_id))["state"]
    assert not after["trial_approved"]
    assert all(after["items"][asset] == before[asset] for asset in rest)
    claim = await store.claim(job_id, trial, 3)
    assert claim["edit_base_key"] == "outputs/two.png"

    now += LEASE
    assert set(await store.recover_queue()) == {(job_id, asset, 1) for asset in rest[1:]}
    retried = await store.retry(tenant_id, job_id, trial, attempt=3)
    history = retried["state"]["items"][trial]["history"]
    assert [entry["attempt"] for entry in history] == [1, 2, 3]
    assert history[1]["instruction"] == "修圆绳"
    assert history[2] == {
        "status": "failed", "attempt": 3, "instruction": "继续微调",
        "error": style_unify_store.LEASE_EXPIRED,
    }
    claim = await store.claim(job_id, trial, 4)
    assert claim["edit_base_key"] == "outputs/two.png"


@pytest.mark.parametrize("status", ["ready", "review_required"])
async def test_results_are_required_for_approval_and_versioned_retry(db_engine, snapshot, status):
    store = StyleUnifyStore(db_engine)
    tenant_id, user_id = uuid4(), uuid4()
    job_id = (await store.create(tenant_id, user_id, uuid4(), DIGEST, snapshot))["id"]
    trial = snapshot["trial_asset_id"]
    assert await store.claim(job_id, trial, 1)
    assert await store.finish(job_id, trial, 1, status=status)

    for action in (
        store.approve_trial(tenant_id, job_id, reviewer_id=user_id),
        store.approve_trial(tenant_id, job_id, attempt=1, note="人工检查", reviewer_id=user_id),
        store.retry(tenant_id, job_id, trial, attempt=1, instruction="再试一次"),
    ):
        with pytest.raises(StyleUnifyError) as rejected:
            await action
        assert rejected.value.status == 409

    if status == "review_required":
        await store.retry(tenant_id, job_id, trial)
        assert (await store.claim(job_id, trial, 2))["edit_base_key"] is None


async def test_recovery_expires_only_lost_attempts_and_keeps_queued_work(
    db_engine, snapshot, monkeypatch
):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(style_unify_store, "now_utc", lambda: now)
    store = StyleUnifyStore(db_engine)
    tenant_id = uuid4()
    job_id = (await store.create(tenant_id, uuid4(), uuid4(), DIGEST, snapshot))["id"]
    trial, lost, live, queued = (item["asset_id"] for item in snapshot["items"])
    assert await store.claim(job_id, trial, 1) is not None
    assert await store.finish(job_id, trial, 1, status="ready", result_key="outputs/trial.png")
    await store.approve_trial(tenant_id, job_id)
    await store.run_remaining(tenant_id, job_id)
    assert await store.claim(job_id, lost, 1) is not None
    now += timedelta(minutes=1)
    assert await store.claim(job_id, live, 1) is not None

    now += LEASE - timedelta(minutes=1)
    assert await store.recover_queue() == [(job_id, queued, 1)]
    row = await store.get(tenant_id, job_id)
    items = row["state"]["items"]
    assert row["active"] is True
    assert items[lost]["status"] == "failed"
    assert items[lost]["attempt"] == 1
    assert items[lost]["error"]
    assert "lease_until" not in items[lost]
    assert items[live]["status"] == "running"
    assert await store.claim(job_id, lost, 1) is None
    assert not await store.finish(job_id, lost, 1, status="ready", result_key="outputs/late.png")

    now += timedelta(minutes=1)
    assert not await store.finish(job_id, live, 1, status="ready", result_key="outputs/late.png")
    assert (await store.get(tenant_id, job_id))["state"]["items"][live]["status"] == "failed"
    assert await store.claim(job_id, queued, 1) is not None
    assert await store.finish(job_id, queued, 1, status="ready", result_key="outputs/queued.png")
    assert (await store.get(tenant_id, job_id))["active"] is False
    assert await store.recover_queue() == []


async def test_tenant_scopes_reads_mutations_and_idempotency(db_engine, snapshot, monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(style_unify_store, "now_utc", lambda: now)
    store = StyleUnifyStore(db_engine)
    tenant_a, tenant_b, key = uuid4(), uuid4(), uuid4()
    first = await store.create(tenant_a, uuid4(), key, DIGEST, snapshot)
    now += timedelta(seconds=1)
    latest = await store.create(tenant_a, uuid4(), uuid4(), DIGEST, snapshot)
    assert await store.submission(tenant_b, key, DIGEST) is None
    other = await store.create(tenant_b, uuid4(), key, "b" * 64, snapshot)
    assert other["id"] != first["id"]
    assert [row["id"] for row in await store.list_jobs(tenant_a, 0, 1)] == [latest["id"]]
    assert [row["id"] for row in await store.list_jobs(tenant_a, 1, 10)] == [first["id"]]
    assert [row["id"] for row in await store.list_jobs(tenant_b, 0, 10)] == [other["id"]]

    for action in (store.get, store.approve_trial, store.run_remaining):
        with pytest.raises(StyleUnifyError) as hidden:
            await action(tenant_b, first["id"])
        assert hidden.value.status == 404
    with pytest.raises(StyleUnifyError) as hidden_retry:
        await store.retry(tenant_b, first["id"], snapshot["trial_asset_id"])
    assert hidden_retry.value.status == 404
    with pytest.raises(StyleUnifyError) as missing_asset:
        await store.retry(tenant_a, first["id"], uuid4())
    assert missing_asset.value.status == 404
    assert (await store.get(tenant_a, first["id"]))["state"] == first["state"]

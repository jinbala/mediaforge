from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
import respx
from sqlalchemy import update

from mediaforge.db import amazon_monitor_store as store
from mediaforge.db.tables import AmazonMonitorTable, TenantTable, UserTable
from mediaforge.models.amazon_monitor import MonitorObservation
from mediaforge.orchestrator import amazon_monitor as worker
from mediaforge.rag.amazon_research import AMAZON, search_url
from tests import test_amazon_store_depth

research_api = test_amazon_store_depth.api

API = "/api/v1/research/amazon/monitors"
ASIN = "B000000001"
PRODUCT = f"{AMAZON}/dp/{ASIN}"
KEYWORD = "linen pants"
PRODUCT_HTML = """
<h1 id="productTitle">Linen pants</h1>
<div id="corePriceDisplay_desktop_feature_div">
  <span class="a-price"><span class="a-offscreen">$29.99</span></span>
  <span class="basisPrice"><span class="a-offscreen">$39.99</span></span>
</div>
<span id="price_inside_buybox">$28.99</span>
<span id="couponFeature"><span class="couponLabelText">Save 5% with coupon</span></span>
<span id="acrCustomerReviewText">1,234 ratings</span>
<div id="SalesRank">Best Sellers Rank #432 in Clothing #19 in Casual Pants</div>
<div id="productDetails_feature_div"><table>
  <tr><th>Date First Available</th><td>January 1, 2026</td></tr>
</table></div>
"""


@pytest.fixture
async def api(research_api, monkeypatch):
    client, owner, identity, _, maker = research_api
    monkeypatch.setattr(store, "get_session", maker.begin)
    async with maker.begin() as session:
        session.add(TenantTable(tenant_id=owner[0], name="Fixture", api_key_hash="fixture"))
        await session.flush()
        session.add(
            UserTable(
                user_id=owner[1],
                tenant_id=owner[0],
                email="monitor@example.test",
                password_hash="fixture",
            )
        )
    return client, owner, identity, maker


async def add(client, source=ASIN, keyword=""):
    response = await client.post(API, json={"source": source, "keyword": keyword})
    assert response.status_code == 200, response.text
    return response.json()


async def test_monitor_crud_deduplicates_and_scopes_every_operation(api):
    client, owner, identity, _ = api
    assert (
        await client.post(API, json={"source": "https://amazon.co.uk/dp/" + ASIN})
    ).status_code == 422
    target = await add(client, PRODUCT + "?tag=example", " Linen  Pants ")
    duplicate = await add(client, ASIN.lower(), "linen pants")
    assert target == duplicate
    assert target["source_url"] == PRODUCT
    assert target["keyword"] == "Linen Pants"
    endpoint = f"{API}/{target['id']}"
    thresholds = await client.put(f"{endpoint}/thresholds", json={"search_positions": 3, "stale_hours": 48})
    assert thresholds.json()["thresholds"]["search_positions"] == 3
    paused = await client.put(endpoint, json={"enabled": False})
    assert paused.json()["enabled"] is False
    assert (await add(client, ASIN, "LINEN PANTS"))["enabled"] is False
    assert await worker.sample_due_targets() == 0

    for outsider in ((owner[0], uuid4()), (uuid4(), owner[1])):
        identity["owner"] = outsider
        assert (await client.get(API)).json() == []
        assert (await client.get(endpoint)).status_code == 404
        assert (await client.put(endpoint, json={"enabled": True})).status_code == 404
        assert (await client.put(f"{endpoint}/thresholds", json={"search_positions": 2})).status_code == 404
        assert (await client.delete(endpoint)).status_code == 404
    identity["owner"] = owner
    assert (await client.put(endpoint, json={"enabled": True})).json()["enabled"] is True
    assert (await client.delete(endpoint)).status_code == 204
    assert (await client.get(API)).json() == []


def test_alert_comparison_skips_failed_and_unobserved_metrics():
    now = datetime.now(UTC)
    baseline = MonitorObservation(status="observed", source_url=PRODUCT, observed_at=now - timedelta(days=3),
                                  price=20, currency="USD", search_rank=2, sponsored=False)
    timed_out = MonitorObservation(status="failed", source_url=PRODUCT, observed_at=now - timedelta(days=2),
                                   price=50, currency="USD", issue_code="timeout")
    unobserved = MonitorObservation(status="observed", source_url=PRODUCT, observed_at=now - timedelta(days=1),
                                    issue_code="target_not_observed", search_sample_count=10)
    current = MonitorObservation(status="observed", source_url=PRODUCT, observed_at=now, price=25,
                                 currency="USD", search_rank=6, sponsored=False)
    thresholds = store.MonitorThresholds(price_percent=20, search_positions=3)
    alerts = store.observation_alerts(current, [unobserved, timed_out, baseline], thresholds)
    assert [(alert.metric, alert.change, alert.baseline_at) for alert in alerts] == [
        ("price", 25, baseline.observed_at), ("search", 4, baseline.observed_at),
    ]
    assert store.observation_alerts(timed_out, [baseline], thresholds) == []
    assert store.observation_alerts(unobserved, [baseline], thresholds) == []


@respx.mock
async def test_periodic_product_monitor_persists_partial_and_failed_with_older_sample(api):
    client, _, _, maker = api
    target = await add(client)
    endpoint = f"{API}/{target['id']}"
    route = respx.get(PRODUCT).mock(return_value=httpx.Response(200, text=PRODUCT_HTML))
    assert (await client.get(endpoint)).json()["samples"] == []
    assert await worker.sample_due_targets() == 1
    assert await worker.sample_due_targets() == 0
    assert route.call_count == 1
    first = (await client.get(endpoint)).json()["samples"][0]
    assert first["status"] == "observed"
    assert [first[key] for key in ("price", "list_price", "featured_price", "currency")] == [
        29.99,
        39.99,
        28.99,
        "USD",
    ]
    assert first["promotion"] == "Save 5% with coupon"
    assert first["rating_count"] == 1234
    assert first["first_available"] == "January 1, 2026"
    assert [(item["category"], item["rank"]) for item in first["bsr"]] == [
        ("Clothing", 432),
        ("Casual Pants", 19),
    ]

    # 快进至下一次到期，不改已有观察。用同一监控复核部分成功和公开页限流。
    async def advance(response: httpx.Response):
        async with maker.begin() as session:
            await session.execute(
                update(AmazonMonitorTable)
                .where(
                    AmazonMonitorTable.id == UUID(target["id"]),
                )
                .values(next_at=datetime.now(UTC))
            )
        route.mock(return_value=response)
        assert await worker.sample_due_targets() == 1

    await advance(httpx.Response(200, text='<h1 id="productTitle">Linen pants</h1>'))
    await advance(httpx.Response(429))
    history = (await client.get(endpoint)).json()["samples"]
    assert [item["status"] for item in history] == ["failed", "partial", "observed"]
    assert history[0]["issue_code"] == "throttled"
    assert history[1]["price"] is None and history[1]["bsr"] == []
    assert history[-1] == first


@respx.mock
async def test_keyword_sample_distinguishes_position_absence_and_empty_page(api):
    client, _, _, _ = api
    target = await add(client, keyword=KEYWORD)
    monitor = store.MonitorTarget.model_validate(target)
    url = search_url(KEYWORD)

    def card(asin: str):
        return f"""
            <div data-component-type="s-search-result" data-asin="{asin}">
              <h2><a href="/dp/{asin}"><span>Linen pants</span></a></h2>
            </div>
        """

    route = respx.get(url).mock(
        return_value=httpx.Response(200, text=card("B000000002") + card(ASIN))
    )
    assert await worker.sample_due_targets() == 1
    first = (await client.get(f"{API}/{target['id']}")).json()["samples"][0]
    assert first["source_url"] == url
    assert (first["search_rank"], first["search_sample_count"]) == (2, 2)

    route.mock(return_value=httpx.Response(200, text=card("B000000002")))
    missing = await worker.collect_observation(monitor)
    assert (missing.status, missing.search_rank, missing.search_sample_count) == (
        "observed",
        None,
        1,
    )
    route.mock(return_value=httpx.Response(200, text="<p>Unrecognized results</p>"))
    empty = await worker.collect_observation(monitor)
    assert (empty.status, empty.search_rank, empty.search_sample_count) == ("partial", None, 0)


async def test_expired_monitor_lease_recovery_rejects_replayed_and_deleted_results(api):
    client, _, _, _ = api
    target = await add(client)
    now = datetime.now(UTC)
    original, first_token = await store.claim_due(now)
    assert await store.claim_due(now + timedelta(seconds=15)) is None
    recovered, second_token = await store.claim_due(now + store.LEASE)
    assert original == recovered and first_token != second_token
    observation = MonitorObservation(status="observed", source_url=PRODUCT, observed_at=now)
    assert not await store.save_observation(original, first_token, observation)
    assert await store.save_observation(recovered, second_token, observation)
    assert not await store.save_observation(recovered, second_token, observation)
    endpoint = f"{API}/{target['id']}"
    assert len((await client.get(endpoint)).json()["samples"]) == 1
    later, token = await store.claim_due(now + 2 * store.INTERVAL)
    assert (await client.delete(endpoint)).status_code == 204
    assert not await store.save_observation(later, token, observation)


async def test_monitor_cap_and_disabled_account(api, monkeypatch):
    client, owner, _, maker = api
    monkeypatch.setattr(store, "MAX_TARGETS", 1)
    await add(client)
    assert (await client.post(API, json={"source": ASIN, "keyword": KEYWORD})).status_code == 409
    async with maker.begin() as session:
        await session.execute(
            update(UserTable).where(UserTable.user_id == owner[1]).values(status="disabled")
        )
    assert await store.claim_due(datetime.now(UTC)) is None

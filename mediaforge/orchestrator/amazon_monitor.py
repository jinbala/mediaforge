"""从现有公开采集器读取小样本，按监控目标保存证据。"""

import asyncio
from datetime import UTC, datetime

from loguru import logger

from mediaforge.db import amazon_monitor_store as store
from mediaforge.models.amazon_monitor import MonitorObservation, MonitorRank, MonitorTarget
from mediaforge.rag.amazon_product_collection import collect_product, collect_search
from mediaforge.rag.amazon_research import AmazonFetchError, amazon_public_client, search_url
from mediaforge.workers.amazon_product_finance import product_category_ranks

SAMPLES_PER_TICK = 3


async def collect_observation(target: MonitorTarget) -> MonitorObservation:
    source = search_url(target.keyword) if target.keyword else target.source_url
    try:
        async with asyncio.timeout(18), amazon_public_client() as client:
            if target.keyword:
                sample = await collect_search(client, target.keyword)
                match = next((row for row in sample.rows if row.asin == target.asin), None)
                return MonitorObservation(
                    status="observed" if sample.rows else "partial",
                    source_url=sample.url,
                    observed_at=sample.collected_at,
                    search_rank=match.rank if match else None,
                    sponsored=match.sponsored if match else None,
                    search_sample_count=len(sample.rows),
                    issue=None if sample.rows else "Amazon 未返回可识别的搜索商品卡。",
                    issue_code=None if sample.rows else "no_search_cards",
                )
            page = await collect_product(client, target.source_url)
            bsr = [
                MonitorRank(category_key=key, category=label, rank=rank)
                for key, (rank, label) in product_category_ranks(page.product).items()
                if rank is not None
            ]
            price = page.price_amount if page.currency == "USD" else None
            count = (page.product.rating_count or "").replace(",", "")
            rating_count = int(count) if count.isascii() and count.isdecimal() else None
            missing = []
            if price is None:
                missing.append("美元页面价")
            if not bsr:
                missing.append("可识别类目 BSR")
            if rating_count is None:
                missing.append("评分数")
            return MonitorObservation(
                status="partial" if missing else "observed",
                source_url=page.product.url,
                observed_at=page.collected_at,
                price=price,
                currency="USD"
                if any(
                    value is not None
                    for value in (price, page.list_price_amount, page.featured_price_amount)
                )
                else None,
                list_price=page.list_price_amount,
                featured_price=page.featured_price_amount,
                promotion=page.promotion,
                bsr=bsr,
                rating_count=rating_count,
                first_available=page.product.first_available,
                issue="未读到" + "、".join(missing) if missing else None,
                issue_code="missing_fields" if missing else None,
            )
    except AmazonFetchError as exc:
        reason, code = str(exc), exc.code
    except TimeoutError:
        reason, code = "读取 Amazon 页面超时。", "timeout"
    except Exception:
        logger.exception("Amazon monitoring parser failed for target {}", target.id)
        reason, code = "采样处理失败，稍后会按计划重新采集。", "processing_error"
    return MonitorObservation(
        status="failed",
        source_url=source,
        observed_at=datetime.now(UTC),
        issue=reason,
        issue_code=code,
    )


async def sample_due_targets() -> int:
    saved = 0
    # 单轮最多读取三个公开页面，领取后立即采集，数据库锁不等待网络。
    for _ in range(SAMPLES_PER_TICK):
        claim = await store.claim_due(datetime.now(UTC))
        if claim is None:
            break
        target, token = claim
        observation = await collect_observation(target)
        saved += await store.save_observation(target, token, observation)
    return saved

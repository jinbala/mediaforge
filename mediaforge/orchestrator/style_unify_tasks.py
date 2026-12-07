from uuid import UUID

from loguru import logger

from mediaforge.celery_app import celery_app
from mediaforge.db.engine import get_engine
from mediaforge.db.style_unify_store import StyleUnifyStore
from mediaforge.orchestrator.style_unify import edit_item
from mediaforge.orchestrator.tasks import _run_async


async def _process(store: StyleUnifyStore, job_id: UUID, asset_id: str, attempt: int):
    claim = await store.claim(job_id, asset_id, attempt)
    if claim is None:
        return
    try:
        result = await edit_item(
            claim["tenant_id"], job_id, asset_id, attempt, claim["snapshot"],
            instruction=claim["instruction"], edit_base_key=claim["edit_base_key"],
        )
    except Exception as exc:
        logger.warning("Style unification failed for job {}: {}", job_id, type(exc).__name__)
        result = {"status": "failed", "error": "修图失败，请核对来源图片及生成服务后重试"}
    await store.finish(job_id, asset_id, attempt, **result)


@celery_app.task(name="mediaforge.orchestrator.style_unify_tasks.process_item", ignore_result=True)
def process_item(job_id: str, asset_id: str, attempt: int):
    async def run():
        await _process(StyleUnifyStore(get_engine()), UUID(job_id), asset_id, attempt)

    _run_async(run())


@celery_app.task(
    name="mediaforge.orchestrator.style_unify_tasks.dispatch_queued", ignore_result=True
)
def dispatch_queued() -> int:
    async def recover():
        return await StyleUnifyStore(get_engine()).recover_queue()

    queued = _run_async(recover())
    count = 0
    for job_id, asset_id, attempt in queued:
        try:
            process_item.apply_async(args=[str(job_id), asset_id, attempt], expires=110)
        except Exception as exc:
            logger.warning("Style unification dispatch unavailable: {}", type(exc).__name__)
            break
        count += 1
    return count

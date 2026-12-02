from uuid import UUID

from loguru import logger

from mediaforge.celery_app import celery_app
from mediaforge.db.engine import get_engine
from mediaforge.db.recolor_store import RecolorStore
from mediaforge.orchestrator.recolor import generate_version
from mediaforge.orchestrator.tasks import _run_async


@celery_app.task(name="mediaforge.orchestrator.recolor_tasks.process_version", ignore_result=True)
def process_version(version_id: str) -> None:
    _run_async(generate_version(RecolorStore(get_engine()), UUID(version_id)))


@celery_app.task(name="mediaforge.orchestrator.recolor_tasks.dispatch_queued", ignore_result=True)
def dispatch_queued() -> int:
    ids = _run_async(RecolorStore(get_engine()).recover_queue())
    count = 0
    for version_id in ids:
        try:
            process_version.apply_async(args=[str(version_id)], expires=110)
            count += 1
        except Exception as exc:
            logger.warning(
                "Recolor dispatch unavailable; durable queue will retry ({})", type(exc).__name__
            )
            break
    return count

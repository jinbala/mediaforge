import asyncio
import json
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from alembic.script import ScriptDirectory
from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy import text

from mediaforge.celery_app import celery_app
from mediaforge.config import get_settings
from mediaforge.db.engine import get_engine
from mediaforge.gateway.dependencies import get_admin_tenant
from mediaforge.models.tenant import Tenant
from mediaforge.rag.factory import get_vector_store
from mediaforge.storage import get_storage

router = APIRouter(prefix="/api/v1/operations", tags=["ops"])


async def _migration() -> dict:
    migrations = Path(__file__).resolve().parents[3] / "alembic"
    heads = sorted(ScriptDirectory(str(migrations)).get_heads())
    async with get_engine().connect() as connection:
        current = sorted((await connection.execute(text("SELECT version_num FROM alembic_version"))).scalars())
    return {"status": "ok" if current and current == heads else "outdated", "current": current, "expected": heads}


async def _queue() -> dict:
    connection = celery_app.connection_for_read()
    if connection.transport.driver_type != "redis":
        return {"status": "unsupported"}
    channel = connection.transport.Channel
    options = celery_app.conf.broker_transport_options
    queues = ("high", "normal", "low")
    steps = options.get("priority_steps", channel.priority_steps)
    prefix = options.get("global_keyprefix", "")
    async with Redis.from_url(celery_app.conf.broker_url, socket_timeout=3, socket_connect_timeout=3) as redis:
        async with redis.pipeline(transaction=False) as pipeline:
            for queue in queues:
                for priority in steps:
                    suffix = f"{channel.sep}{priority}" if priority else ""
                    pipeline.llen(f"{prefix}{queue}{suffix}")
            sizes = await pipeline.execute()
    return {
        "status": "ok",
        "waiting": {queue: sum(sizes[index * len(steps):(index + 1) * len(steps)]) for index, queue in enumerate(queues)},
    }


async def _storage() -> dict:
    await get_storage().check_bucket()
    return {"status": "ok"}


async def _index() -> dict:
    settings = get_settings()
    if not settings.milvus_uri or not settings.dashscope_api_key:
        return {"status": "unconfigured", "affects": "reference_search"}
    result = await get_vector_store().health()
    if result.get("status") != "ok":
        return {"status": "unavailable", "affects": "reference_search"}
    return {"status": "ok", "count": result.get("count", 0)}


async def _check(probe) -> dict:
    try:
        return await asyncio.wait_for(probe(), 5)
    except Exception:
        return {"status": "unavailable"}


@router.get("/readiness")
async def readiness(tenant: Tenant = Depends(get_admin_tenant)):
    """Read-only checks. Never return connection strings, provider keys or exception text."""
    return await collect_readiness()


async def collect_readiness() -> dict:
    settings = get_settings()
    checks = await asyncio.gather(*map(_check, (_migration, _queue, _storage, _index)))
    try:
        build_version = version("mediaforge")
    except PackageNotFoundError:
        build_version = "source"
    return {
        "version": build_version,
        "checks": dict(zip(("migration", "queue", "storage", "index"), checks, strict=True)),
        "system_model": "configured" if settings.openrouter_api_key else "unconfigured",
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(collect_readiness()), indent=2))

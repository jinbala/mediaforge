import asyncio
from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from mediaforge.config import configure_langsmith_environment, get_settings
from mediaforge.gateway.middleware.csrf import CsrfMiddleware
from mediaforge.gateway.middleware.defense import PromptInjectionMiddleware
from mediaforge.gateway.middleware.observability import ObservabilityMiddleware
from mediaforge.gateway.middleware.rate_limit import limiter
from mediaforge.gateway.routers import (
    agent,
    amazon_research,
    api_keys,
    auth,
    batch,
    gallery,
    gallery_templates,
    image_provider,
    models,
    operations,
    products,
    rag,
    recolor,
    style_unify,
    task_review,
    tasks,
    tenant,
    upload,
)
from mediaforge.logging import setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(
        level=settings.log_level,
        log_format=settings.log_format,
        log_file=settings.log_file,
        log_rotation=settings.log_rotation,
        log_retention=settings.log_retention,
        log_compression=settings.log_compression,
    )
    logger.info(
        "MediaForge starting up (log_level={} allow_self_signup={})",
        settings.log_level,
        settings.allow_self_signup,
    )

    from mediaforge.orchestrator.agent_graph import initialize_checkpointer

    await initialize_checkpointer()

    # Auto-seed RAG vector store if empty
    try:
        from mediaforge.rag.factory import get_vector_store

        vector_store = get_vector_store()
        health = await vector_store.health()
        if health.get("count", 0) == 0:
            project_root = Path(__file__).resolve().parents[2]
            default_csv = project_root / "data" / "products.csv"
            if default_csv.exists():
                logger.info("RAG vector store is empty, auto-seeding from {}", default_csv)
                from mediaforge.gateway.routers.rag import _parse_csv, _rows_to_items
                from mediaforge.rag.ingest import embed_and_upsert

                content = await asyncio.to_thread(default_csv.read_bytes)
                rows = _parse_csv(content)
                rows = _rows_to_items(rows)
                if rows:
                    await embed_and_upsert(
                        rows,
                        image_base_dir=getenv("RAG_IMAGE_BASE_DIR") or str(project_root / "images"),
                    )
    except Exception as exc:
        logger.warning("Auto-seed RAG failed (non-fatal): {}", exc)

    yield

    # --- Shutdown: release all resources ---
    try:
        from mediaforge.orchestrator.agent_graph import close_checkpointer

        await close_checkpointer()
    except Exception:
        pass
    try:
        from mediaforge.db.engine import close_engine

        await close_engine()
    except Exception:
        pass
    try:
        from mediaforge.db.redis_client import close_redis

        await close_redis()
    except Exception:
        pass
    try:
        from mediaforge.http_clients import close_clients

        await close_clients()
    except Exception:
        pass
    await logger.complete()


settings = get_settings()
configure_langsmith_environment(settings)

app = FastAPI(title="MediaForge", version="0.1.0", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Middleware registration order matters: Starlette runs them in REVERSE order.
# Desired runtime chain (outer → inner): Observability → CORS → CSRF → Defense.
# So register: Defense, CSRF, CORS, Observability.
app.add_middleware(PromptInjectionMiddleware)
app.add_middleware(CsrfMiddleware)

cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)
app.add_middleware(ObservabilityMiddleware)

# Routers
app.include_router(agent.router)
app.include_router(amazon_research.router)
app.include_router(api_keys.router)
app.include_router(auth.router)
app.include_router(batch.router)
app.include_router(image_provider.router)
app.include_router(gallery.router)
app.include_router(gallery_templates.router)
app.include_router(models.router)
app.include_router(operations.router)
app.include_router(products.router)
app.include_router(recolor.router)
app.include_router(style_unify.router)
app.include_router(tasks.router)
app.include_router(task_review.router)
app.include_router(tenant.router)
app.include_router(upload.router)
app.include_router(rag.router)


@app.get("/health", tags=["ops"])
async def health():
    """Liveness probe — returns 200 as long as the process is running."""
    return {"status": "ok"}


@app.get("/ready", tags=["ops"])
async def ready():
    """Readiness probe — checks DB, Redis, and assistant memory mode."""
    checks: dict[str, str] = {}
    ok = True

    # PostgreSQL
    try:
        from mediaforge.db.engine import get_engine

        async with get_engine().connect() as conn:
            await conn.execute(__import__("sqlalchemy").text("SELECT 1"))
        checks["db"] = "ok"
    except Exception:
        checks["db"] = "unavailable"
        ok = False

    # Redis
    try:
        from mediaforge.db.redis_client import get_redis

        r = await get_redis()
        await r.ping()
        checks["redis"] = "ok"
    except Exception:
        checks["redis"] = "unavailable"
        ok = False

    from mediaforge.orchestrator.agent_graph import get_checkpointer_status

    memory_status = get_checkpointer_status()
    checks["agent_memory"] = memory_status

    if memory_status != "postgres" and settings.app_env.lower() == "production":
        ok = False

    if not ok:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=503, content={"status": "degraded", "checks": checks})
    return {
        "status": "degraded" if memory_status == "memory" else "ok",
        "checks": checks,
    }

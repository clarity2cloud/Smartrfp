import time as _time
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse

from app.api.v1 import (
    answers,
    dashboard,
    export,
    knowledge_base,
    questions,
    rfps,
    users,
    webhooks,
)

# Import missing routers that might be used
try:
    from app.api.v1 import credits, prompts
except ImportError:
    credits = None
    prompts = None
from app.config import settings
from app.utils.logger import logger

app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    description="SmartRFP Backend API",
    docs_url="/docs",
    redoc_url="/redoc",
)

# Stub limiter for backward compatibility (rate limiting disabled)
limiter = None


# ── Custom OpenAPI schema (Authorize button) ─────────────────────────────────
def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=settings.APP_NAME,
        version="1.0.0",
        description="""## SmartRFP Backend API
""",
        routes=app.routes,
    )
    openapi_schema["components"]["securitySchemes"] = {
        "HTTPBearer": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "Paste the access_token returned by GET /api/v1/sso",
        },
    }
    openapi_schema["security"] = [{"HTTPBearer": []}]
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi  # type: ignore[method-assign]


# ── Request-ID + latency + access-log middleware ──────────────────────────────
# Reused string literals (SonarQube python:S1192)
_LIT_API_V1 = "/api/v1"


# Paths we never log (health probes, k8s liveness checks)
_SILENT_PATHS = {"/", "/health", "/health/deep"}


@app.middleware("http")
async def request_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())[:8]
    t0 = _time.monotonic()
    response = await call_next(request)
    elapsed_ms = round((_time.monotonic() - t0) * 1000)

    response.headers["X-Request-ID"] = request_id
    response.headers["X-Response-Time-Ms"] = str(elapsed_ms)

    # Skip logging for health probes
    if request.url.path not in _SILENT_PATHS:
        status = response.status_code
        # WARN on 4xx/5xx so they stand out; INFO otherwise
        log = logger.warning if status >= 400 else logger.info
        log(
            "{} {} {} | {}ms | req={}",
            request.method,
            request.url.path,
            status,
            elapsed_ms,
            request_id,
        )

    return response


# ── CORS ─────────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Routers ──────────────────────────────────────────────────────────────────
app.include_router(rfps.router, prefix=_LIT_API_V1)
app.include_router(questions.router, prefix=_LIT_API_V1)
app.include_router(answers.router, prefix=_LIT_API_V1)
app.include_router(knowledge_base.router, prefix=_LIT_API_V1)
app.include_router(export.router, prefix=_LIT_API_V1)
app.include_router(dashboard.router, prefix=_LIT_API_V1)
app.include_router(users.router, prefix=_LIT_API_V1)
app.include_router(webhooks.router, prefix=_LIT_API_V1)

# Optional routers (may not be available)
if credits:
    app.include_router(credits.router, prefix=_LIT_API_V1)
if prompts:
    app.include_router(prompts.router, prefix=_LIT_API_V1)


# ── Health endpoints ──────────────────────────────────────────────────────────
@app.get("/")
async def root():
    return {"message": "Welcome to SmartRFP Backend API", "docs": "/docs", "version": "1.0.0"}


@app.get("/health")
async def health_check():
    return {"status": "healthy", "env": settings.ENV}


@app.get("/health/deep", summary="Deep health check — DB + storage connectivity")
async def health_deep():
    import time as _t

    results: dict = {"env": settings.ENV, "checks": {}}
    overall = "healthy"

    # Check Appwrite DB
    try:
        t0 = _t.monotonic()
        from app.core.database import supabase

        supabase.table("rfps").select("id").limit(1).execute()
        results["checks"]["database"] = {"status": "ok", "latency_ms": round((_t.monotonic() - t0) * 1000)}
    except Exception as exc:
        results["checks"]["database"] = {"status": "error", "detail": str(exc)[:200]}
        overall = "degraded"

    # Check NVIDIA NIM reachability (HEAD to base URL)
    try:
        import httpx

        t0 = _t.monotonic()
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(
                "https://integrate.api.nvidia.com/v1/models",
                headers={"Authorization": f"Bearer {settings.NVIDIA_API_KEY}"},
            )
        results["checks"]["nvidia_nim"] = {
            "status": "ok" if r.status_code < 500 else "error",
            "latency_ms": round((_t.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results["checks"]["nvidia_nim"] = {"status": "error", "detail": str(exc)[:200]}
        overall = "degraded"

    results["status"] = overall
    status_code = 200 if overall == "healthy" else 503
    return JSONResponse(content=results, status_code=status_code)


def _blocking_appwrite_setup():
    """Run setup_appwrite.main() in a thread — provisions all missing schema."""
    import logging

    try:
        import setup_appwrite

        setup_appwrite.main()
        logging.info("[startup] Appwrite schema verified/provisioned")
    except (Exception, SystemExit) as exc:
        logging.warning(f"[startup] Appwrite schema setup skipped: {exc}")


@app.on_event("startup")
async def log_startup():
    logger.info(
        "SmartRFP starting | env={} host={}:{} log={}",
        settings.ENV,
        settings.HOST,
        settings.PORT,
        settings.LOG_LEVEL,
    )


@app.on_event("startup")
async def auto_provision_appwrite_schema():
    """Blocking startup: only runs when AUTO_PROVISION_SCHEMA=True (production k8s)."""
    if not settings.AUTO_PROVISION_SCHEMA:
        return
    import asyncio
    import logging

    loop = asyncio.get_event_loop()
    try:
        await loop.run_in_executor(None, _blocking_appwrite_setup)
    except Exception as exc:
        logging.warning(f"[startup] Appwrite auto-provision failed: {exc}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        limit_max_requests=1000,
        timeout_keep_alive=120,
        limit_concurrency=100,
        backlog=2048,
        timeout_graceful_shutdown=30,
    )

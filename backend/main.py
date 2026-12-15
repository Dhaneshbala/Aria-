"""ARIA Backend — FastAPI main entry point."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.staticfiles import StaticFiles

try:
    from slowapi.errors import RateLimitExceeded
    from slowapi.middleware import SlowAPIMiddleware
except ImportError:
    RateLimitExceeded = None  # type: ignore
    SlowAPIMiddleware = None  # type: ignore

from config.settings import settings
from models.database import DATA_DIR
from routers import (
    admin_router,
    adminapi_router,
    agent_router,
    agent_tasks_router,
    auth_router,
    chat_router,
    computer_router,
    diagram_router,
    docs_router,
    imagegen_router,
    intelligence_router,
    kb_router,
    maths_router,
    mistakes_router,
    profile_router,
    research_router,
    study_router,
    syllabus_router,
    v2_router,
    voice_router,
)
from routers.backup import router as backup_router
from routers.notebooks import router as notebooks_router
from routers.system import router as system_router
from routers.todos import router as todos_router
from services.online_guard import install as _install_online_guard

# Log to console AND to aria.log (used by the "send logs" support flow)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log_file = DATA_DIR / "aria.log"
try:
    from logging.handlers import RotatingFileHandler

    _file_handler = RotatingFileHandler(
        log_file, maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    _file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logging.getLogger().addHandler(_file_handler)
except Exception as e:
    logging.getLogger(__name__).debug("Rotating log handler failed: %s", e)
    try:
        _file_handler = logging.FileHandler(log_file, encoding="utf-8")
        _file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logging.getLogger().addHandler(_file_handler)
    except Exception as e2:
        logging.getLogger(__name__).debug("Log file disabled: %s", e2)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Fail-loud: bound off-localhost with no server password = open API.
    try:
        if (
            settings.aria_host not in ("127.0.0.1", "localhost", "::1")
            and not settings.aria_api_token
        ):
            logging.getLogger(__name__).warning(
                "ARIA bound to %s with NO ARIA_API_TOKEN — the API is open "
                "to the network. Set ARIA_API_TOKEN or bind 127.0.0.1.",
                settings.aria_host,
            )
    except Exception:
        pass
    # startup: idle learner + warm nomic-embed-text (12s cold → 0.1s warm)
    try:
        from services.idle_learner_service import start_idle_learner

        start_idle_learner()
    except Exception as e:
        logging.getLogger(__name__).debug("Idle learner not started: %s", e)
    # UI-entered provider keys (Admin → AI Keys) apply process-wide here —
    # no restart needed from that point on.
    try:
        from services.secrets_store import apply_to_settings

        n = apply_to_settings()
        if n:
            logging.getLogger(__name__).info(
                "secrets.json: %d provider key setting(s) applied", n
            )
    except Exception as e:
        logging.getLogger(__name__).debug("Secrets apply failed: %s", e)
    # ARIA_WARM_EMBED=0 is used by the desktop headless smoke: it still boots
    # the full API/UI server but never loads a model or calls Ollama inference.
    if os.environ.get("ARIA_WARM_EMBED", "1") != "0":
        try:
            import asyncio as _aio

            from models.database import MODELS as _M
            from services.ollama_service import OllamaService

            async def _warm_embed():
                try:
                    await _aio.wait_for(
                        OllamaService().embed(
                            _M.get("embedding", "qwen3-embedding:0.6b"), "warmup ok"
                        ),
                        timeout=65,
                    )
                    logging.getLogger(__name__).info(
                        "embed warmup ok (%s)", _M.get("embedding")
                    )
                except Exception as e:
                    logging.getLogger(__name__).debug("embed warmup failed: %s", e)

            _aio.create_task(_warm_embed())
        except Exception as e:
            logging.getLogger(__name__).debug("Warmup scheduling failed: %s", e)
    yield
    # shutdown
    try:
        from services.idle_learner_service import stop_idle_learner

        stop_idle_learner()
    except Exception as e:
        logging.getLogger(__name__).debug("Idle learner stop failed: %s", e)


app = FastAPI(title="ARIA — AI Study Assistant", version="2.1.0", lifespan=_lifespan)

# Rate limiting — protects local Ollama from abuse / tight loops.
# Shared Limiter lives in services/rate_limit.py so routers (chat) enforce
# against the SAME instance instead of raising their own disjoint state.
from services.rate_limit import limiter as _shared_limiter

if _shared_limiter:
    limiter = _shared_limiter
    app.state.limiter = limiter
    app.add_middleware(SlowAPIMiddleware)
    from fastapi.responses import PlainTextResponse

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limit_handler(request: Request, exc: RateLimitExceeded):
        return PlainTextResponse(f"Rate limited: {exc.detail}", status_code=429)


@app.middleware("http")
async def api_token_gate(request: Request, call_next):
    """Server-password gate for shared hosting.

    Off by default (empty token = today's localhost behaviour, tests
    unaffected). When ARIA_API_TOKEN is set, remote /api callers need
    `Authorization: Bearer <token>`; loopback + /api/health stay open.
    Accounts mode (ARIA_AUTH_MODE=accounts) owns authentication instead —
    the static password is ignored there so real session tokens are never
    rejected by the outer gate (services/gate.py enforces everything).

    Registered BEFORE CORS (CORS wraps this) so 401 responses still carry
    CORS headers and the browser shows a clean message instead of an opaque
    network error.
    """
    from services import accounts as _accounts

    if (
        settings.aria_api_token
        and not _accounts.accounts_enabled()
        and request.url.path.startswith("/api")
        and request.url.path != "/api/health"
    ):
        from routers.agent import _is_loopback_host

        client = request.client
        host = client.host if client else ""
        authed = request.headers.get("authorization", "") == (
            f"Bearer {settings.aria_api_token}"
        )
        if not _is_loopback_host(host) and not authed:
            return JSONResponse(
                status_code=401,
                content={"detail": "unauthorized: server password required"},
            )
    return await call_next(request)


@app.middleware("http")
async def friendly_errors(request: Request, call_next):
    """Convert unhandled exceptions into friendly JSON + record a crash."""
    try:
        return await call_next(request)
    except Exception as e:
        logging.getLogger(__name__).exception(
            "Unhandled error on %s %s", request.method, request.url.path
        )
        try:
            from services.telemetry_service import record_crash

            record_crash("backend", e)
        except Exception as e2:
            logging.getLogger(__name__).debug("record_crash failed: %s", e2)
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "type": "friendly",
                    "message": "Something went wrong on ARIA's side. "
                    "Your data is safe — please try again.",
                    "hint": "If this keeps happening, use Settings → Send logs to support.",
                }
            },
        )


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "microphone=(self)"
    return resp


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    import uuid

    # bump idle learner activity on any request
    try:
        from services.idle_learner_service import bump_activity

        bump_activity()
    except Exception as e:
        logging.getLogger(__name__).debug("bump_activity failed: %s", e)
    req_id = request.headers.get("X-Request-ID", str(uuid.uuid4())[:8])
    # structured log: method path id
    logging.getLogger("aria.request").info(
        "%s %s id=%s", request.method, request.url.path, req_id
    )
    resp = await call_next(request)
    resp.headers["X-Request-ID"] = req_id
    return resp


# Prometheus metrics (pure-ASGI, runs outside the middleware stack above)
try:
    from services.metrics import MetricsMiddleware

    app.add_middleware(MetricsMiddleware)
except Exception as e:
    logging.getLogger(__name__).debug("Metrics disabled: %s", e)


for router in [
    chat_router,
    study_router,
    docs_router,
    research_router,
    voice_router,
    admin_router,
    agent_router,
    agent_tasks_router,
    computer_router,
    v2_router,
    auth_router,
    adminapi_router,
    kb_router,
    intelligence_router,
    notebooks_router,
    backup_router,
    system_router,
    todos_router,
    imagegen_router,
    diagram_router,
    maths_router,
    mistakes_router,
    profile_router,
    syllabus_router,
]:
    app.include_router(router)

# Section 13 Stage 1: accounts gate — local mode keeps today's behaviour.
from services.gate import install as _install_gate

_install_gate(app)

# Online safety, outermost after CORS: when ARIA_LOCAL_TOOLS=0, reject
# /api/computer* and /api/agent* before the auth gate or any router can act.
# Starlette treats the most recently added middleware as outermost, so this
# order is deliberately CORS → online guard → gate → routes. The guard must
# answer 403 for everyone (signed in or not); the gate must never turn a
# blocked local-tool path into a 401 first.
_install_online_guard(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health():
    import shutil

    du = shutil.disk_usage(DATA_DIR)
    free_gb = round(du.free / (1024**3), 1)
    try:
        from services.ollama_service import OllamaService

        ollama_ok = (await OllamaService().health()).get("ok", False)
    except Exception as e:
        logging.getLogger(__name__).debug("Health ollama check failed: %s", e)
        ollama_ok = False
    try:
        from services.memory_guard import limit_gib

        memory_limit_gb = limit_gib()
    except Exception:
        memory_limit_gb = 8.0
    try:
        from services.online_quota import load_snapshot

        load = load_snapshot()
    except Exception:
        load = {}
    return {
        "status": "ok",
        "version": "2.1.0",
        "ollama": ollama_ok,
        "disk_free_gb": free_gb,
        "memory_limit_gb": memory_limit_gb,
        "load": load,
        "data_dir": str(DATA_DIR),
    }


# ── Desktop single-server UI (opt-in) ─────────────────────────────────────────
# ARIA_SERVE_UI=1 serves the Vite build from the same origin as the API
# (desktop shell). Default is unchanged: without the flag, unknown paths 404
# exactly as before and the Vite dev proxy keeps working. A missing build is
# non-fatal — log and skip SPA serving rather than crashing boot.
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
_SPA_RESERVED_ROOTS = frozenset({"api", "docs", "redoc", "openapi.json"})


def install_spa_serving(
    application: FastAPI, dist_dir: str | Path | None = None
) -> bool:
    """Mount /assets and SPA-fallback to index.html. Returns True if enabled.

    Does nothing unless ARIA_SERVE_UI=1, so importing this module in tests or
    dev never changes the API's default 404 behaviour.
    """
    if os.environ.get("ARIA_SERVE_UI") != "1":
        return False
    dist = (Path(dist_dir) if dist_dir is not None else FRONTEND_DIST).resolve()
    index = dist / "index.html"
    logger = logging.getLogger(__name__)
    if not index.is_file():
        logger.warning(
            "ARIA_SERVE_UI=1 but %s is missing — UI not served. "
            "Build it with: cd frontend && npm run build",
            index,
        )
        return False

    assets = dist / "assets"
    if assets.is_dir():
        application.mount(
            "/assets",
            StaticFiles(directory=assets, check_dir=False),
            name="spa-assets",
        )

    @application.middleware("http")
    async def _spa_cache_headers(request: Request, call_next):
        """Keep the app shell fresh while allowing immutable hashed assets.

        Without these headers a browser/PWA can reuse an old index.html after
        a rebuild, then request a chunk name that the new build no longer has
        (the "Failed to fetch dynamically imported module" failure).
        """
        response = await call_next(request)
        if response.status_code < 400:
            path = request.url.path
            if path.startswith("/assets/"):
                response.headers["Cache-Control"] = (
                    "public, max-age=31536000, immutable"
                )
            elif path in {
                "/",
                "/index.html",
                "/sw.js",
                "/manifest.webmanifest",
            } or response.headers.get("content-type", "").startswith("text/html"):
                response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response

    @application.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    async def spa_fallback(request: Request, full_path: str):
        # API/docs keep their JSON 404 (and never leak static files).
        root = full_path.split("/", 1)[0]
        if (
            request.method not in ("GET", "HEAD")
            or root in _SPA_RESERVED_ROOTS
            or root == "assets"  # missing build/assets: don't boot the SPA
        ):
            raise HTTPException(status_code=404, detail="Not found")
        try:
            candidate = (dist / full_path).resolve()
            candidate.relative_to(dist)
        except (OSError, ValueError):
            # Path traversal / invalid path — never fall back to a file
            # outside frontend/dist.
            raise HTTPException(status_code=404, detail="Not found") from None
        if candidate.is_file():
            return FileResponse(candidate)
        # Client-side routes (/study/plan, /admin, …) boot the SPA.
        return FileResponse(index)

    logger.info("Serving desktop UI from %s", dist)
    return True


install_spa_serving(app)


if __name__ == "__main__":
    import uvicorn

    # Localhost only by default — never expose ARIA (which can run file/terminal
    # operations) to the local network. Override with ARIA_HOST/ARIA_PORT env.
    # workdir is backend/, so app lives at main:app (not backend.main:app).
    uvicorn.run(
        "main:app", host=settings.aria_host, port=settings.aria_port, reload=True
    )

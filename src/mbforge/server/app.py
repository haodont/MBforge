"""MBForge Web Application — FastAPI factory.

Pure-Python backend serving both the API and the React frontend.
Replaces the Tauri/Rust shell with a standard web application.
"""

# Tests:
#   tests/conftest.py
#   tests/unit/routers/test_pipeline.py
#   tests/unit/test_app.py
#   tests/unit/test_frontend_fallback.py
#   tests/unit/test_lifespan.py
#   tests/unit/test_routers_smoke.py
#   tests/unit/test_version_consistency.py

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from mbforge.foundation.errors import MBForgeError
from mbforge.foundation.logger import (
    configure_uvicorn_access_logging,
    get_logger,
    push_diagnostic,
    reset_request_path,
    set_request_path,
)
from mbforge.foundation.paths import APP_VERSION, SOURCE_ROOT

logger = get_logger("mbforge.server.app")


def _is_expected_client_disconnect(context: dict[str, object]) -> bool:
    """Identify Windows' normal SSE client-close transport reset."""
    exc = context.get("exception")
    if not isinstance(exc, ConnectionResetError):
        return False
    return (
        getattr(exc, "winerror", None) == 10054
        or getattr(exc, "errno", None) == 10054
        or 10054 in exc.args
    )


def _development_frontend_origins() -> list[str]:
    """Return the local Vite origins allowed to make direct API requests."""
    port = os.environ.get("MBFORGE_FRONTEND_PORT", "5173")
    configured_host = os.environ.get("MBFORGE_FRONTEND_HOST")
    hosts = {"localhost", "127.0.0.1"}
    if configured_host:
        hosts.add(configured_host)
    return [f"http://{host}:{port}" for host in sorted(hosts)]


def _log_prewarm_done(task: asyncio.Task[dict[str, str]]) -> None:
    """Surface background prewarm failures instead of losing them."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("Background model prewarm failed: %s", exc)


def _agent_requested() -> bool:
    """The Python agent starts with the backend unless explicitly disabled.

    ``MBFORGE_AGENT`` is the switch; ``MBFORGE_AGENT_RELAY`` is the name older
    launchers already export and keeps working. Any other value (including
    unset) starts the in-process agent, because there is no Node build left to
    wait for.
    """
    value = (
        os.environ.get("MBFORGE_AGENT") or os.environ.get("MBFORGE_AGENT_RELAY") or "on"
    )
    return value.strip().lower() not in ("0", "off", "false", "no")


async def _start_agent(app: FastAPI) -> bool:
    """Best-effort agent start: a missing provider config leaves /state failed."""
    if not _agent_requested():
        return False
    session = getattr(app.state, "agent_session", None)
    if session is None:
        return False
    try:
        await session.start()
    except Exception as exc:  # noqa: BLE001 - the API must serve even when the agent cannot
        logger.warning("Python agent failed to start: %s", exc)
        return False
    return True


async def _stop_agent(app: FastAPI) -> None:
    session = getattr(app.state, "agent_session", None)
    if session is None:
        return
    try:
        await session.stop()
    except Exception as exc:  # noqa: BLE001 - shutdown must not be blocked by the agent
        logger.warning("Python agent did not shut down cleanly: %s", exc)


class SPAStaticFiles(StaticFiles):
    """Serve the React entry point for client-side routes."""

    async def get_response(self, path: str, scope):  # type: ignore[no-untyped-def]
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            # API paths must keep their normal JSON 404 behavior. Static asset
            # paths with an extension should also remain genuine 404s.
            if exc.status_code != 404 or path.startswith("api/") or Path(path).suffix:
                raise
            return await super().get_response("index.html", scope)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown."""
    logger.info("MBForge web application starting...")

    loop = asyncio.get_running_loop()
    previous_loop_exception_handler = loop.get_exception_handler()

    def handle_loop_exception(
        current_loop: asyncio.AbstractEventLoop, context: dict[str, object]
    ) -> None:
        if _is_expected_client_disconnect(context):
            logger.debug(
                "Client connection reset during transport cleanup: %s",
                context.get("message", "connection reset"),
            )
            return
        if previous_loop_exception_handler is not None:
            previous_loop_exception_handler(current_loop, context)
        else:
            current_loop.default_exception_handler(context)

    loop.set_exception_handler(handle_loop_exception)

    # Start the durable queue worker for the configured library so rows
    # orphaned by a previous crash/restart are reclaimed and drained.
    from mbforge.foundation.config import load_global_config
    from mbforge.server.ingest import worker

    cfg = load_global_config()

    if cfg.library_root:
        from mbforge.db.sqlite.database import DatabaseManager

        # The queue worker assumes the unified database schema already exists.
        # Initialize it before scheduling the worker so a newly created or
        # previously empty library.db cannot reach the reclaim query first.
        DatabaseManager.get(cfg.library_root).initialize()
        worker.ensure_queue_worker(cfg.library_root)

    prewarm_task: asyncio.Task[dict[str, str]] | None = None
    agent_started = await _start_agent(app)
    if os.environ.get("MBFORGE_PREWARM_MODELS") == "1":
        from mbforge.foundation.inference.prewarm import prewarm_models

        # Fire-and-forget: prewarm must not delay first-request handling.
        prewarm_task = asyncio.create_task(asyncio.to_thread(prewarm_models))
        prewarm_task.add_done_callback(_log_prewarm_done)
    try:
        yield
    finally:
        logger.info("MBForge shutting down...")
        # Cancel only tasks this application owns. Sweeping asyncio.all_tasks()
        # would also cancel the uvicorn server task that is awaiting this
        # shutdown, aborting graceful shutdown with a CancelledError traceback.
        if prewarm_task is not None and not prewarm_task.done():
            prewarm_task.cancel()

        if agent_started:
            await _stop_agent(app)

        # Ordered shutdown: workers → executor drain → backends → registry
        from mbforge.server.process import orchestrate_shutdown

        await orchestrate_shutdown(timeout=30.0)

        loop.set_exception_handler(previous_loop_exception_handler)
        logger.info("Shutdown complete")


# ---------------------------------------------------------------------------
# Request-path middleware + central exception handlers
# ---------------------------------------------------------------------------
#
# Production runs through this factory, so central handlers cover every
# `include_router` route on the main app (including molparser / models /
# pdf-render). The standalone model sidecar (`mbforge.server:app`) was
# removed — the main app registers the same local-model routers itself.


async def _request_path_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Push the current request path into a ContextVar so JSON file logs
    and the diagnostic ring buffer can attach it without API changes."""
    token = set_request_path(request.url.path)
    try:
        return await call_next(request)
    finally:
        reset_request_path(token)


def _severity_to_level(severity: str) -> int:
    return {
        "debug": logging.DEBUG,
        "info": logging.INFO,
        "warning": logging.WARNING,
        "error": logging.ERROR,
        "fatal": logging.CRITICAL,
    }.get(severity, logging.ERROR)


async def _mbforge_error_handler(request: Request, exc: MBForgeError) -> JSONResponse:
    """Central handler for MBForgeError + subclasses.

    Logs at the level implied by `exc.severity`, pushes a record into the
    diagnostic ring buffer, and returns a JSON body the front-end can
    introspect via `AppError`. Only a server fault (5xx) carries a stack
    trace: a 4xx is an expected client outcome (for example, reading the
    Patent facts of a document that has not been analyzed yet), and its
    message already identifies the cause.
    """
    level = _severity_to_level(exc.severity)
    logger.log(
        level,
        "MBForgeError on %s: %s [%s/%s]",
        request.url.path,
        exc.message,
        exc.error_code,
        exc.category,
        extra={
            "mbforge_error_code": exc.error_code,
            "mbforge_status_code": exc.status_code,
            "mbforge_severity": exc.severity,
            "mbforge_category": exc.category,
            "mbforge_context": exc.context,
        },
        exc_info=exc.status_code >= 500,
    )
    push_diagnostic(
        {
            "level": logging.getLevelName(level),
            "logger": "mbforge.server.app.exception_handler",
            "message": exc.message,
            "error_code": exc.error_code,
            "status_code": exc.status_code,
            "severity": exc.severity,
            "category": exc.category,
            "context": exc.context,
        }
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "success": False,
            "error": exc.message,
            "detail": exc.detail,
            "error_code": exc.error_code,
            "severity": exc.severity,
            "category": exc.category,
            "context": exc.context,
            "timestamp": time.time(),
        },
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all for non-MBForgeError exceptions. Always fatal, generic code."""
    logger.error(
        "Unhandled on %s: %s",
        request.url.path,
        exc,
        exc_info=exc,
        extra={
            "mbforge_error_code": "internal_error",
            "mbforge_status_code": 500,
            "mbforge_severity": "fatal",
            "mbforge_category": "unhandled",
            "mbforge_context": {"exception_type": type(exc).__name__},
        },
    )
    push_diagnostic(
        {
            "level": "CRITICAL",
            "logger": "mbforge.server.app.exception_handler",
            "message": str(exc) or type(exc).__name__,
            "error_code": "internal_error",
            "status_code": 500,
            "severity": "fatal",
            "category": "unhandled",
            "context": {"exception_type": type(exc).__name__},
        }
    )
    # Operator-friendly default; do not leak stack frames to the client.
    return JSONResponse(
        status_code=500,
        content={
            "success": False,
            "error": "Internal server error",
            "error_code": "internal_error",
            "severity": "fatal",
            "category": "unhandled",
            "context": {},
            "timestamp": time.time(),
        },
    )


def create_app(serve_frontend: bool | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Parameters
    ----------
    serve_frontend:
        When ``True``, mount the React build (from ``frontend/dist`` or the
        ``FRONTEND_DIST`` / PyInstaller location) at the root path so a
        single port can serve both API and SPA. When ``False``, only the
        API is exposed; the SPA is expected to be served by Vite on
        :5173. When ``None`` (the default), the value falls back to the
        ``MBFORGE_SERVE_FRONTEND`` env var (``"1"`` → True, otherwise
        False). Tests can pass an explicit value to opt in/out without
        touching process-wide state.
    """
    # The composition root is the only place that selects persistence
    # implementations.  Application code consumes the repository port and
    # never constructs DatabaseManager itself.
    from mbforge.db.sqlite.repositories import create_repositories
    from mbforge.server.runtime_provider import create_runtime_provider
    from mbforge.service.pipeline.runtime import create_pipeline_runtime
    from mbforge.service.ports import (
        configure_pipeline_runtime,
        configure_repository_factory,
        configure_runtime_provider,
    )

    configure_repository_factory(create_repositories)
    configure_runtime_provider(create_runtime_provider())
    configure_pipeline_runtime(create_pipeline_runtime())
    configure_uvicorn_access_logging()
    app = FastAPI(
        title="MBForge",
        description="Molecular Science AI Workbench",
        version=APP_VERSION,
        lifespan=lifespan,
    )
    app.state.started_at = time.time()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_development_frontend_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Exception handlers run before route resolution returns, capturing
    # errors thrown anywhere in the main app graph.
    app.add_exception_handler(MBForgeError, _mbforge_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)

    # Request-path ContextVar middleware (must be added before any
    # router-level middleware to ensure it covers all routes).
    app.middleware("http")(_request_path_middleware)

    # Register all routers. The workbench is a display surface plus explicit
    # human-owned writes: the §4 session actions under /api/v1/agent and model
    # profiles under /api/v1/settings. The PDF -> CSV upload is the one
    # byte-transport exception; it checks the same capability token.
    from mbforge.api.http import agent as agent_http
    from mbforge.api.http import capabilities, review, sar
    from mbforge.api.http.api_surface import FastApiSurfaceProvider
    from mbforge.api.http.documents import library, pdf
    from mbforge.api.http.documents import (
        project_docs as docs_router,
    )
    from mbforge.api.http.molecule import chem, molecule
    from mbforge.api.http.pipeline import pipeline
    from mbforge.api.http.system import diagnostics, health, settings

    app.include_router(library.router, prefix="/api/v1/library", tags=["library"])
    app.include_router(pipeline.router, prefix="/api/v1/pipeline", tags=["pipeline"])
    app.include_router(molecule.router, prefix="/api/v1/molecule", tags=["molecule"])
    app.include_router(chem.router, prefix="/api/v1/chem", tags=["chem"])
    app.include_router(health.router, prefix="/api/v1", tags=["health"])
    app.include_router(pdf.router, prefix="/api/v1/pdf", tags=["pdf"])
    app.include_router(review.router, prefix="/api/v1/review", tags=["review"])
    app.include_router(sar.router, prefix="/api/v1/sar", tags=["sar"])
    app.include_router(
        capabilities.router, prefix="/api/v1/capabilities", tags=["capabilities"]
    )
    app.include_router(
        diagnostics.router, prefix="/api/v1/diagnostics", tags=["diagnostics"]
    )
    app.include_router(docs_router.router, prefix="/api/v1/docs/pages", tags=["docs"])
    app.include_router(agent_http.router, prefix="/api/v1/agent", tags=["agent"])
    app.include_router(settings.router, prefix="/api/v1/settings", tags=["settings"])

    # Snapshot the live route/request contract once, after every router is
    # mounted, for the read-only get_api_surface capability.
    app.state.api_surface = FastApiSurfaceProvider(app)

    # The agent: one event ring plus the in-process Python session. Mounted
    # unconditionally so /api/v1/agent/state can honestly report "offline"; the
    # lifespan starts it unless MBFORGE_AGENT=off.
    from mbforge.foundation.config import load_global_config
    from mbforge.server.agent_host.event_hub import EventHub
    from mbforge.server.agent_host.event_log import event_log_path
    from mbforge.server.agent_host.python_agent import (
        PythonAgentSession,
        agent_env,
        backend_url_from_env,
    )

    app.state.event_hub = EventHub()
    _agent_env = agent_env()
    _library_root = load_global_config().library_root or str(SOURCE_ROOT / "library")
    app.state.agent_session = PythonAgentSession(
        app.state.event_hub,
        library_root=_library_root,
        backend_url=backend_url_from_env(),
        workspace=SOURCE_ROOT,
        event_log=event_log_path(_agent_env),
    )

    # Serve React frontend in production
    # Priority: FRONTEND_DIST env > dev path
    _env_dist = os.environ.get("FRONTEND_DIST")
    if _env_dist:
        frontend_dist = Path(_env_dist)
    else:
        # `parents[3]` is the repository root: this file lives at
        # `src/mbforge/server/app.py`, so three levels up is `src/`.
        frontend_dist = Path(__file__).parents[3] / "frontend" / "dist"
    # Mount the React build only when explicitly requested. Dev mode keeps
    # the Vite server (5173) and the API server (18792) separated; set
    # MBFORGE_SERVE_FRONTEND=1 (or pass serve_frontend=True) to serve the
    # bundle from the API port (single-port / production deployments).
    if serve_frontend is None:
        serve_frontend = os.environ.get("MBFORGE_SERVE_FRONTEND", "0") == "1"
    if serve_frontend and frontend_dist.exists():
        app.mount(
            "/",
            SPAStaticFiles(directory=str(frontend_dist), html=True),
            name="frontend",
        )
        logger.info("Frontend served from API: %s", frontend_dist)
    elif serve_frontend and not frontend_dist.exists():
        logger.warning(
            "MBFORGE_SERVE_FRONTEND=1 but %s does not exist; skipping mount",
            frontend_dist,
        )
    else:
        logger.info(
            "Frontend not mounted (set MBFORGE_SERVE_FRONTEND=1 to serve from API port)"
        )

    return app


app = create_app()

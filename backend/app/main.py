"""FastAPI application: JSON API under /api and the built dashboard (single origin)."""

from __future__ import annotations

import importlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings
from app.core.logging import configure_logging
from app.core.security import CSRF_HEADER

log = logging.getLogger("atlas.api")

# Routers are discovered by module name so independent workstreams can add them without editing this file
# in conflicting ways. Each module must expose ``router``.
ROUTER_MODULES = [
    "app.api.auth",
    "app.api.system",
    "app.api.overview",
    "app.api.jobs",
    "app.api.companies",
    "app.api.contacts",
    "app.api.applications",
    "app.api.handoffs",
    "app.api.extension",
    "app.api.approvals",
    "app.api.outreach",
    "app.api.documents",
    "app.api.profile",
    "app.api.activity",
    "app.api.settings",
    "app.api.notifications",
    "app.api.misc",
]
ROUTER_ERRORS: dict[str, str] = {}

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        # CSRF: state-changing API calls must carry a custom header (cannot be sent cross-site without CORS).
        if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/"):
            if not request.headers.get(CSRF_HEADER):
                return JSONResponse({"detail": "Missing CSRF header"}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not request.url.path.startswith("/api/"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self'; connect-src 'self'; font-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'self'; form-action 'self'",
            )
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging("api")
    from app.bootstrap import bootstrap
    from app.db import init_db

    init_db()
    bootstrap()
    worker = None
    if get_settings().embedded_worker:
        from app.orchestrator.worker import EmbeddedWorker

        worker = EmbeddedWorker()
        worker.start()
        log.info("embedded worker started")
    yield
    if worker is not None:
        worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Atlas Apply API", version="0.1.0", lifespan=lifespan,
                  docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(SecurityMiddleware)
    for name in ROUTER_MODULES:
        try:
            module = importlib.import_module(name)
            app.include_router(module.router)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                ROUTER_ERRORS[name] = repr(exc)
                log.exception("router %s failed to import", name)
        except Exception as exc:  # pragma: no cover
            ROUTER_ERRORS[name] = repr(exc)
            log.exception("router %s failed to import", name)

    dist = settings.frontend_dist

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):  # noqa: ANN202
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (dist / full_path).resolve()
        if full_path and candidate.is_file() and dist.resolve() in candidate.parents:
            return FileResponse(candidate)
        index = dist / "index.html"
        if index.exists():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse(
            {"detail": "Dashboard not built. Run `make build` (or use the Vite dev server on :5173)."},
            status_code=503,
        )

    return app


app = create_app()

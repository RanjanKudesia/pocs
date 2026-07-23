"""FastAPI application factory, lifespan wiring and the health endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from http import HTTPStatus
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from interview_agent import __version__
from interview_agent.api import rest, ws
from interview_agent.api.deps import build_runtime
from interview_agent.api.runtime import Runtime
from interview_agent.api.ws import ConnectionRegister
from interview_agent.errors import InterviewAgentError
from interview_agent.logging import configure_logging, get_logger
from interview_agent.settings import Settings, check_environment, get_settings

log = get_logger(__name__)


class HealthResponse(BaseModel):
    """Liveness: enough to identify what is running, and nothing that can fail."""

    status: Literal["ok"] = "ok"
    version: str
    environment: str
    sessions: int = Field(default=0, description="How many interviews are open.")


class ReadyResponse(BaseModel):
    """Readiness: whether every dependency this service needs is answering."""

    status: Literal["ready", "not_ready"]
    checks: dict[str, bool] = Field(default_factory=dict)


def _lifespan(settings: Settings) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan context manager bound to this app's settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(level=settings.log_level, json_output=settings.environment != "dev")
        check_environment()
        app.state.runtime = app.state.runtime or build_runtime(settings)
        app.state.connections = ConnectionRegister()
        app.state.channels = {}

        log.info("service.startup", version=__version__, environment=settings.environment)
        yield

        await app.state.runtime.shut_down(
            grace_s=settings.shutdown_grace_s, channels=app.state.channels
        )
        log.info("service.shutdown", version=__version__)

    return lifespan


async def _interview_agent_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Map the exception hierarchy onto the shared error envelope."""
    if not isinstance(exc, InterviewAgentError):  # pragma: no cover — registered per type
        raise exc
    log.warning("request.failed", code=exc.code, status=int(exc.status))
    return JSONResponse(status_code=int(exc.status), content=exc.to_envelope())


def create_app(settings: Settings | None = None, *, runtime: Runtime | None = None) -> FastAPI:
    """Build the application.

    ``runtime`` is injected by tests so the whole service can run against fakes; in
    production it is assembled from settings at startup.
    """
    resolved = settings or get_settings()

    app = FastAPI(
        title="Interview Agent",
        version=__version__,
        description=(
            "Runs a single session with a category manager to confirm, correct and "
            "complete a machine-inferred understanding of a workbook."
        ),
        lifespan=_lifespan(resolved),
    )
    app.state.settings = resolved
    app.state.runtime = runtime
    app.state.connections = ConnectionRegister()
    app.state.channels = {}
    app.add_exception_handler(InterviewAgentError, _interview_agent_error_handler)
    app.include_router(rest.router)
    app.include_router(ws.router)

    @app.get("/health", tags=["ops"], summary="Liveness")
    async def health() -> HealthResponse:
        """Report that the process is up and which build it is.

        Deliberately cannot fail: a liveness probe that depends on storage restarts a
        healthy process every time a bucket has a bad minute. Use ``/ready`` for that.
        """
        runtime: Runtime | None = app.state.runtime

        return HealthResponse(
            version=__version__,
            environment=resolved.environment,
            sessions=len(runtime.session_ids) if runtime else 0,
        )

    @app.get(
        "/ready",
        tags=["ops"],
        summary="Readiness",
        responses={503: {"description": "A dependency this service needs is not answering."}},
    )
    async def ready(response: Response) -> ReadyResponse:
        """Report whether every dependency is answering."""
        runtime: Runtime | None = app.state.runtime
        checks = await runtime.check_dependencies() if runtime else {}
        healthy = bool(checks) and all(checks.values())

        if not healthy:
            response.status_code = int(HTTPStatus.SERVICE_UNAVAILABLE)
        return ReadyResponse(status="ready" if healthy else "not_ready", checks=checks)

    return app


def __getattr__(name: str) -> FastAPI:
    """Build the app on first access to ``interview_agent.main:app``.

    Lazy so that importing this module — which a test suite does early — does not
    itself read the environment. Uvicorn's import string resolves through here.
    """
    if name == "app":
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

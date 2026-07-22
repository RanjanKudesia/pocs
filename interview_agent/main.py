"""FastAPI application factory, lifespan wiring and the health endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from interview_agent import __version__
from interview_agent.errors import InterviewAgentError
from interview_agent.logging import configure_logging, get_logger
from interview_agent.settings import Settings, check_environment, get_settings

log = get_logger(__name__)


class HealthResponse(BaseModel):
    """Liveness payload: enough to identify what is running, nothing more."""

    status: Literal["ok"] = "ok"
    version: str
    environment: str


def _lifespan(settings: Settings) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the lifespan context manager bound to this app's settings."""

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        configure_logging(level=settings.log_level, json_output=settings.environment != "dev")
        check_environment()
        log.info("service.startup", version=__version__, environment=settings.environment)
        yield
        log.info("service.shutdown", version=__version__)

    return lifespan


async def _interview_agent_error_handler(_: Request, exc: Exception) -> JSONResponse:
    """Map the exception hierarchy onto the shared error envelope."""
    if not isinstance(exc, InterviewAgentError):  # pragma: no cover — registered per type
        raise exc
    log.warning("request.failed", code=exc.code, status=int(exc.status))
    return JSONResponse(status_code=int(exc.status), content=exc.to_envelope())


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application. Every dependency is resolved from ``settings``."""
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
    app.add_exception_handler(InterviewAgentError, _interview_agent_error_handler)

    @app.get("/health", tags=["ops"])
    async def health() -> HealthResponse:
        """Report that the process is up and which build it is."""
        return HealthResponse(version=__version__, environment=resolved.environment)

    return app


app = create_app()

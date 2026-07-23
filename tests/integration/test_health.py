"""The app starts and reports its identity on /health."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from interview_agent import __version__, main
from interview_agent.errors import SessionNotFoundError
from interview_agent.main import create_app


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        yield test_client


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == __version__


def test_openapi_schema_generates(client: TestClient) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert "/health" in response.json()["paths"]


def test_domain_error_is_mapped_to_error_envelope() -> None:
    app: FastAPI = create_app()

    @app.get("/boom")
    async def boom() -> None:
        raise SessionNotFoundError("No session with that id.", details={"session_id": "s-1"})

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/boom")

    assert response.status_code == 404
    assert response.json() == {
        "type": "error",
        "code": "session_not_found",
        "message": "No session with that id.",
        "details": {"session_id": "s-1"},
    }


def test_the_module_level_app_is_built_on_first_access() -> None:
    """`uvicorn interview_agent.main:app` resolves through the lazy attribute."""
    assert isinstance(main.app, FastAPI)

    with pytest.raises(AttributeError, match="no attribute"):
        _ = main.not_a_thing  # type: ignore[attr-defined]

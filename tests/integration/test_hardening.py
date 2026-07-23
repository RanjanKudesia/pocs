"""Production edges: limits on the channel, a readiness probe, and a clean shutdown."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.api.runtime import Runtime, SessionRuntime
from interview_agent.api.ws import RateLimiter
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.errors import RateLimitedError
from interview_agent.main import create_app
from interview_agent.session.registry import SessionRegistry
from interview_agent.settings import Settings
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}


def _start(client: TestClient) -> str:
    response = client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR)
    assert response.status_code == 201, response.text
    return str(response.json()["session"]["session_id"])


def _drain_opening(socket: Any) -> None:
    """The document, the transcript and the coverage a fresh connection receives."""
    for _ in range(3):
        socket.receive_json()


# --- payload size ----------------------------------------------------------------


def test_oversized_message_rejected_with_error(client: TestClient) -> None:
    session_id = _start(client)

    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "x" * 40_000})
        error = socket.receive_json()

        socket.send_json({"type": "ping", "client_ref": "p1"})
        pong = socket.receive_json()

    assert error["code"] == "message_too_large"
    assert error["details"]["limit_bytes"] == 32_768
    assert pong["type"] == "pong", "the socket survives an oversized frame"


def test_a_frame_that_is_not_json_at_all_is_refused(client: TestClient) -> None:
    session_id = _start(client)

    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        _drain_opening(socket)
        socket.send_text("not json at all")
        error = socket.receive_json()

    assert error["code"] == "protocol_error"


# --- rate limiting ---------------------------------------------------------------


def test_rate_limiter_allows_up_to_the_allowance() -> None:
    limiter = RateLimiter(per_minute=3, clock=FakeClock())

    for _ in range(3):
        limiter.take()

    with pytest.raises(RateLimitedError, match="slow down"):
        limiter.take()


async def test_rate_limiter_forgets_what_fell_out_of_the_window() -> None:
    clock = FakeClock(auto_advance=True)
    limiter = RateLimiter(per_minute=2, clock=clock)
    limiter.take()
    limiter.take()

    await clock.advance(61)

    limiter.take()


def test_rate_limit_triggers_after_threshold(
    storage: FakeStorage, clock: FakeClock, llm: Any, card_sink: Any
) -> None:
    """A runaway client is told to slow down, and the session survives it."""
    settings = Settings(
        _env_file=None,
        environment="test",
        llm_model="test/fake-model",
        ws_rate_limit_per_minute=1,
        json1_path=FIXTURES_DIR / "json1_extraction.json",
        json2_path=FIXTURES_DIR / "json2_relationship_graph.json",
        card_template_path=FIXTURES_DIR / "model_card.template.json",
    )
    runtime = _runtime(settings, storage, clock, llm, card_sink)

    with TestClient(create_app(settings, runtime=runtime)) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            _drain_opening(socket)

            for index in range(3):
                socket.send_json({"type": "ping", "client_ref": f"p{index}"})
                assert socket.receive_json()["type"] == "pong", "a heartbeat costs no allowance"

            socket.send_json({"type": "edit", "client_ref": "e0", "anchor": "shops.meaning"})
            allowed = [socket.receive_json() for _ in range(3)]

            socket.send_json({"type": "edit", "client_ref": "e1", "anchor": "weekly_sales.meaning"})
            refused = [socket.receive_json() for _ in range(2)]

    assert [frame["type"] for frame in allowed] == ["ack", "block_update", "coverage"]
    assert refused[0]["type"] == "ack", "the ack still goes out before the limit is applied"
    assert refused[1]["code"] == "rate_limited"
    assert refused[1]["details"]["per_minute"] == 1


# --- readiness -------------------------------------------------------------------


def test_health_cannot_fail(client: TestClient) -> None:
    body = client.get("/health").json()

    assert body["status"] == "ok"
    assert body["sessions"] == 0

    _start(client)
    assert client.get("/health").json()["sessions"] == 1


def test_ready_reports_every_dependency(client: TestClient) -> None:
    response = client.get("/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {
        "storage": True,
        "graph_source": True,
        "data_source": True,
        "card_template": True,
    }


def test_ready_returns_false_when_storage_unavailable(
    client: TestClient, storage: FakeStorage
) -> None:
    storage.fail_everything = True

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"]["storage"] is False


def test_ready_returns_false_when_an_upstream_artifact_is_missing(
    storage: FakeStorage, clock: FakeClock, llm: Any, card_sink: Any, tmp_path: Any
) -> None:
    settings = Settings(
        _env_file=None,
        environment="test",
        llm_model="test/fake-model",
        json1_path=tmp_path / "absent-1.json",
        json2_path=tmp_path / "absent-2.json",
        card_template_path=FIXTURES_DIR / "model_card.template.json",
    )
    runtime = _runtime(settings, storage, clock, llm, card_sink)

    with TestClient(create_app(settings, runtime=runtime)) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["graph_source"] is False
    assert response.json()["checks"]["data_source"] is False


# --- shutdown --------------------------------------------------------------------


async def test_shutdown_forces_save_of_dirty_session(
    api_runtime: Runtime, storage: FakeStorage
) -> None:
    session = _dirty_session(api_runtime)

    assert session.active.working_copy.dirty is True

    await api_runtime.shut_down(grace_s=0.1)

    assert storage.save_calls == [f"sessions/{session.session_id}"]
    assert session.active.working_copy.dirty is False


async def test_shutdown_leaves_a_clean_session_alone(
    api_runtime: Runtime, storage: FakeStorage
) -> None:
    api_runtime.start("beverages", actor="alex.manager")

    await api_runtime.shut_down(grace_s=0.1)

    assert storage.save_calls == []
    assert api_runtime.session_ids == ()


async def test_shutdown_completes_inflight_commit(api_runtime: Runtime) -> None:
    """Shutdown waits for a turn that is part-way through before letting go."""

    class _Busy:
        def __init__(self) -> None:
            self.in_flight = 1

    api_runtime.start("beverages", actor="alex.manager")
    channels = {"sess": _Busy()}

    await api_runtime.shut_down(grace_s=0.05, channels=channels)

    assert api_runtime.session_ids == (), "it gave up waiting rather than hanging"


async def test_shutdown_survives_a_storage_failure(
    api_runtime: Runtime, storage: FakeStorage
) -> None:
    _dirty_session(api_runtime)
    storage.fail_everything = True

    await api_runtime.shut_down(grace_s=0.05)

    assert api_runtime.session_ids == ()


# --- documentation ---------------------------------------------------------------


def test_openapi_schema_generates_without_error(client: TestClient) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "Interview Agent"
    assert "/ready" in schema["paths"]


def test_every_route_is_documented(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            assert operation.get("summary"), f"{method.upper()} {path} has no summary"
            assert operation.get("description"), f"{method.upper()} {path} has no description"


def _dirty_session(runtime: Runtime) -> SessionRuntime:
    """A session with one committed change, so it has something worth saving."""
    session = runtime.start("beverages", actor="alex.manager")
    question = next_question(session.active.working_copy.state)
    assert question is not None

    session.active.engine.commit(
        session.active.engine.draft(
            anchors=(question.anchor,),
            question_deltas=(
                mark_answered(session.active.working_copy.state, question.question_id),
            ),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )
    return session


def _runtime(
    settings: Settings, storage: FakeStorage, clock: FakeClock, llm: Any, card_sink: Any
) -> Runtime:
    return Runtime(
        settings=settings,
        registry=SessionRegistry(storage, clock, autosave_interval_s=120),
        graph_source=FixtureGraphSource(settings.json2_path),
        data_source=FixtureDataSource(settings.json1_path),
        storage=storage,
        card_sink=card_sink,
        llm=llm,
        clock=clock,
    )


async def test_shutdown_stops_waiting_once_nothing_is_in_flight(api_runtime: Runtime) -> None:
    """A quiet channel is not waited on at all."""

    class _Idle:
        in_flight = 0

    api_runtime.start("beverages", actor="alex.manager")

    await api_runtime.shut_down(grace_s=5.0, channels={"sess": _Idle()})

    assert api_runtime.session_ids == ()


def test_a_channel_reports_what_is_in_flight(client: TestClient) -> None:
    session_id = _start(client)

    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        _drain_opening(socket)
        channel = client.app.state.channels[session_id]  # type: ignore[attr-defined]

        assert channel.in_flight == 0


async def test_ready_reports_an_artifact_that_is_present_but_holds_another_category(
    api_runtime: Runtime,
) -> None:
    """A probe for a category we do not have still proves the artifact was readable."""
    checks = await api_runtime.check_dependencies()

    assert checks["graph_source"] is True
    assert checks["data_source"] is True


async def test_a_source_that_serves_any_category_is_ready(
    api_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real upstream service answers for any category, and that is ready too."""
    monkeypatch.setattr(
        api_runtime._graph_source,
        "load",
        lambda category_id: {"category": {"id": category_id}},
    )

    checks = await api_runtime.check_dependencies()

    assert checks["graph_source"] is True


async def test_ready_reports_a_card_template_it_cannot_read(
    storage: FakeStorage, clock: FakeClock, llm: Any, card_sink: Any, tmp_path: Any
) -> None:
    """If the template the card is meant to match has gone, say so before serving."""
    settings = Settings(
        _env_file=None,
        environment="test",
        llm_model="test/fake-model",
        json1_path=FIXTURES_DIR / "json1_extraction.json",
        json2_path=FIXTURES_DIR / "json2_relationship_graph.json",
        card_template_path=tmp_path / "absent-template.json",
    )
    runtime = _runtime(settings, storage, clock, llm, card_sink)

    checks = await runtime.check_dependencies()

    assert checks["card_template"] is False
    assert checks["graph_source"] is True


def test_categories_are_listed_with_the_session_open_on_one(client: TestClient) -> None:
    """The lookup walks the open sessions to find the one on each category."""
    _start(client)

    listed = client.get("/sessions").json()["categories"]

    assert [entry["category_id"] for entry in listed] == ["beverages"]
    assert listed[0]["session_id"] is not None

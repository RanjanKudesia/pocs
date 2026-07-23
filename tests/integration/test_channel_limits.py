"""A socket that stops answering, and a turn that never returns."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from interview_agent.adapters.card_fixture import StorageCardSink
from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.api.runtime import Runtime
from interview_agent.api.ws import IDLE_CODE
from interview_agent.main import create_app
from interview_agent.session.registry import SessionRegistry
from interview_agent.settings import Settings
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}


class HangingLLM(FakeLLM):
    """A model that never answers, so the turn timeout is the only way out."""

    async def complete(self, **_: Any) -> Any:
        """Wait far longer than any turn is allowed to take."""
        await asyncio.sleep(30)
        raise AssertionError("the turn should have been abandoned long before this")


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        llm_model="test/fake-model",
        json1_path=FIXTURES_DIR / "json1_extraction.json",
        json2_path=FIXTURES_DIR / "json2_relationship_graph.json",
        card_template_path=FIXTURES_DIR / "model_card.template.json",
        **overrides,
    )


def _client(settings: Settings, storage: FakeStorage, clock: FakeClock, llm: FakeLLM) -> Any:
    runtime = Runtime(
        settings=settings,
        registry=SessionRegistry(storage, clock, autosave_interval_s=120),
        graph_source=FixtureGraphSource(settings.json2_path),
        data_source=FixtureDataSource(settings.json1_path),
        storage=storage,
        card_sink=StorageCardSink(storage),
        llm=llm,
        clock=clock,
    )
    return TestClient(create_app(settings, runtime=runtime))


def _read_until_closed(socket: Any) -> None:
    """Keep reading until the server gives up on us."""
    while True:
        socket.receive_json()


def _start(client: TestClient) -> str:
    return str(
        client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR).json()[
            "session"
        ]["session_id"]
    )


# --- heartbeats ------------------------------------------------------------------


def test_a_quiet_socket_is_sent_a_heartbeat(
    storage: FakeStorage, clock: FakeClock, llm: FakeLLM
) -> None:
    """Quiet is not gone: the channel says it is still there rather than closing."""
    settings = _settings(ws_heartbeat_interval_s=1, ws_missed_heartbeats=5)

    with _client(settings, storage, clock, llm) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            for _ in range(3):
                socket.receive_json()
            beat = socket.receive_json()

    assert beat["type"] == "heartbeat"
    assert beat["seq"] == 0


def test_a_socket_that_never_answers_is_closed(
    storage: FakeStorage, clock: FakeClock, llm: FakeLLM
) -> None:
    """One connection per session means a dead socket must not hold the slot."""
    settings = _settings(ws_heartbeat_interval_s=1, ws_missed_heartbeats=2)

    with _client(settings, storage, clock, llm) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            for _ in range(3):
                socket.receive_json()
            socket.receive_json()  # the one heartbeat it gets before we give up

            with pytest.raises(WebSocketDisconnect) as excinfo:
                _read_until_closed(socket)

        assert excinfo.value.code == IDLE_CODE

        connections = client.app.state.connections  # type: ignore[attr-defined]
        deadline = time.monotonic() + 2.0
        while session_id in connections and time.monotonic() < deadline:
            time.sleep(0.01)

        assert session_id not in connections, "the slot is free for the manager to reconnect"


def test_a_client_that_answers_keeps_the_socket(
    storage: FakeStorage, clock: FakeClock, llm: FakeLLM
) -> None:
    settings = _settings(ws_heartbeat_interval_s=1, ws_missed_heartbeats=2)

    with _client(settings, storage, clock, llm) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            for _ in range(3):
                socket.receive_json()

            for index in range(3):
                socket.send_json({"type": "ping", "client_ref": f"p{index}"})
                assert socket.receive_json()["type"] == "pong"


# --- turn timeout ----------------------------------------------------------------


def test_a_turn_that_never_returns_is_abandoned_not_waited_on(
    storage: FakeStorage, clock: FakeClock
) -> None:
    """A hung model must not take the session down with it."""
    settings = _settings(ws_turn_timeout_s=0.2, ws_heartbeat_interval_s=30)

    with _client(settings, storage, clock, HangingLLM()) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            for _ in range(3):
                socket.receive_json()
            socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes."})
            ack, error = socket.receive_json(), socket.receive_json()

            socket.send_json({"type": "ping", "client_ref": "p1"})
            pong = socket.receive_json()

    assert ack["type"] == "ack"
    assert error["code"] == "turn_timed_out"
    assert error["client_ref"] == "c1"
    assert "Nothing was recorded" in error["message"]
    assert pong["type"] == "pong", "the session survives an abandoned turn"


def test_an_abandoned_turn_commits_nothing(storage: FakeStorage, clock: FakeClock) -> None:
    settings = _settings(ws_turn_timeout_s=0.2, ws_heartbeat_interval_s=30)

    with _client(settings, storage, clock, HangingLLM()) as client:
        session_id = _start(client)

        with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
            for _ in range(3):
                socket.receive_json()
            socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes."})
            socket.receive_json()
            socket.receive_json()

        runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
        assert len(runtime.get(session_id).active.working_copy.log) == 0

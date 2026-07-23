"""A session can be picked back up, with its notes and its conversation."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.api.runtime import Runtime
from interview_agent.domain.notes import NoteState
from interview_agent.errors import SessionAlreadyActiveError, SessionNotFoundError
from interview_agent.session.registry import SessionRegistry
from tests.conftest import FIXTURES_DIR
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}
WEEKLY_SALES = "weekly_sales.meaning"
WORDING = "Each row is one product, in one shop, for one week."


def _start(client: TestClient) -> str:
    response = client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR)
    assert response.status_code == 201, response.text
    return str(response.json()["session"]["session_id"])


def _work_and_save(client: TestClient, session_id: str) -> None:
    """Edit a line over the socket, then save, as an interrupted session would have."""
    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        for _ in range(3):
            socket.receive_json()
        socket.send_json(
            {
                "type": "edit",
                "client_ref": "e1",
                "anchor": WEEKLY_SALES,
                "value": WORDING,
                "state": "confirmed",
            }
        )
        for _ in range(3):
            socket.receive_json()

    client.post(f"/sessions/{session_id}/save")


async def _drop(runtime: Runtime, session_id: str) -> None:
    """Forget the session in memory, as a restart would, leaving the document."""
    await runtime.close(session_id, final_save=False)


async def test_a_saved_session_can_be_resumed(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)

    response = client.post(f"/sessions/{session_id}/resume")

    assert response.status_code == 200
    body = response.json()
    assert body["session"]["session_id"] == session_id
    assert body["session"]["seq"] == 1


async def test_resuming_brings_back_every_decision(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/resume")

    note = api_runtime.get(session_id).active.working_copy.state.note_for_str(WEEKLY_SALES)
    assert note is not None
    assert note.text == WORDING
    assert note.state is NoteState.CONFIRMED


async def test_resuming_brings_back_the_conversation(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/resume")
    said = client.get(f"/sessions/{session_id}/transcript").json()["utterances"]

    assert [entry["text"] for entry in said][:1] == [WORDING]
    assert said[-1]["speaker"] == "system"
    assert "picked the session back up" in said[-1]["text"].lower()


async def test_resuming_replays_the_agenda_where_it_was_left(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    before = client.get(f"/sessions/{session_id}").json()["coverage"]
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)

    client.post(f"/sessions/{session_id}/resume")
    after = client.get(f"/sessions/{session_id}").json()["coverage"]

    assert before["blocking"]["answered"] == 0
    assert after["blocking"]["answered"] == 1


async def test_a_resumed_session_can_be_worked_on_again(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)
    client.post(f"/sessions/{session_id}/resume")

    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        opening = [socket.receive_json() for _ in range(3)]
        socket.send_json(
            {
                "type": "edit",
                "client_ref": "e2",
                "anchor": "shops.meaning",
                "value": "One row per shop.",
                "state": "confirmed",
            }
        )
        frames = [socket.receive_json() for _ in range(3)]

    assert opening[1]["type"] == "transcript"
    assert opening[1]["utterances"], "the socket replays what was already said"
    assert frames[1]["seq"] == 2, "sequence numbers carry on where they left off"


async def test_resuming_a_session_that_was_never_saved_is_a_404(client: TestClient) -> None:
    response = client.post("/sessions/no-such-session/resume")

    assert response.status_code == 404
    assert response.json()["code"] == "session_not_found"


async def test_resuming_something_already_open_is_refused(client: TestClient) -> None:
    session_id = _start(client)

    response = client.post(f"/sessions/{session_id}/resume")

    assert response.status_code == 409


async def test_resuming_when_the_category_has_another_session_is_refused(
    api_runtime: Runtime, client: TestClient
) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)
    await _drop(api_runtime, session_id)
    _start(client)

    with pytest.raises(SessionAlreadyActiveError):
        await api_runtime.resume(session_id)


async def test_a_document_that_is_not_there_raises_not_found(
    api_runtime: Runtime, storage: FakeStorage
) -> None:
    with pytest.raises(SessionNotFoundError):
        await api_runtime.resume("never-existed")

    assert storage.load_calls == ["sessions/never-existed"]


def test_the_fold_still_explains_the_state_after_a_round_trip(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    _work_and_save(client, session_id)

    copy = api_runtime.get(session_id).active.working_copy
    restored: Any = copy.from_document(copy.to_document())

    assert restored.log.fold(restored.initial_state) == restored.state
    assert restored.transcript.entries == copy.transcript.entries


async def test_a_runtime_with_no_patch_sink_still_finishes(
    storage: FakeStorage, clock: Any, llm: Any, card_sink: Any, api_settings: Any
) -> None:
    """The patch is an extra output, not a condition of finishing."""
    runtime = Runtime(
        settings=api_settings,
        registry=SessionRegistry(storage, clock, autosave_interval_s=120),
        graph_source=FixtureGraphSource(FIXTURES_DIR / "json2_relationship_graph.json"),
        data_source=FixtureDataSource(FIXTURES_DIR / "json1_extraction.json"),
        storage=storage,
        card_sink=card_sink,
        llm=llm,
        clock=clock,
    )
    session = runtime.start("beverages", actor="alex.manager")

    runtime.finish(session.session_id)
    assert session.build_task is not None
    await session.build_task

    assert session.card.patch_location is None
    assert session.card.location == "cards/beverages/v1"

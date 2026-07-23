"""The turn channel: acks first, sequence numbers throughout, one socket per session."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from interview_agent.agent.nodes.interpret import Interpretation
from interview_agent.agent.nodes.reflect import Reflection
from interview_agent.api.runtime import Runtime
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.domain.notes import NoteState
from tests.fakes.fake_llm import FakeLLM

ACTOR = {"X-Actor": "alex.manager"}
WEEKLY_SALES = "weekly_sales.meaning"
WORDING = "Each row is one product, in one shop, for one week."


def _start(client: TestClient) -> str:
    response = client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR)
    assert response.status_code == 201, response.text
    return str(response.json()["session"]["session_id"])


def _open(client: TestClient, session_id: str) -> Any:
    return client.websocket_connect(f"/ws/sessions/{session_id}")


def _drain_opening(socket: WebSocketTestSession) -> list[dict[str, Any]]:
    """The document, the transcript and the coverage a fresh connection receives."""
    return [socket.receive_json() for _ in range(3)]


def _collect(socket: WebSocketTestSession, count: int) -> list[dict[str, Any]]:
    return [socket.receive_json() for _ in range(count)]


def _answer(llm: FakeLLM, anchors: list[str] | None = None) -> None:
    llm.queue(
        Interpretation(anchors=anchors or [WEEKLY_SALES], text=WORDING, state="confirmed"),
        Reflection(line="Recorded what one row of Weekly Sales stands for."),
    )


# --- connecting ------------------------------------------------------------------


def test_connecting_sends_the_current_document(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        document, transcript, coverage = _drain_opening(socket)

    assert document["type"] == "document"
    assert transcript["type"] == "transcript"
    assert transcript["utterances"] == []
    assert document["seq"] == 0
    assert document["document"]["blocks"]
    assert coverage["type"] == "coverage"
    assert coverage["can_finish"] is False


def test_second_connection_for_same_session_rejected(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as first:
        _drain_opening(first)

        with _open(client, session_id) as second:
            rejection = second.receive_json()

    assert rejection["code"] == "connection_already_open"


def test_connecting_to_an_unknown_session_is_refused(client: TestClient) -> None:
    with _open(client, "no-such-session") as socket:
        rejection = socket.receive_json()

    assert rejection["code"] == "session_not_found"


def test_reconnect_after_disconnect_receives_current_document(
    client: TestClient, llm: FakeLLM
) -> None:
    session_id = _start(client)
    _answer(llm)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes, that is right."})
        _collect(socket, 4)

    with _open(client, session_id) as socket:
        document, _transcript, _coverage = _drain_opening(socket)

    assert document["seq"] == 1
    blocks = {
        block["anchor"]: block for block in document["document"]["blocks"] if "anchor" in block
    }
    assert blocks[WEEKLY_SALES]["text"] == WORDING


# --- a message -------------------------------------------------------------------


def test_ack_sent_before_llm_called(slow_llm_client: TestClient) -> None:
    """The fake model takes a moment; the ack must already be on the wire."""
    client = slow_llm_client
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes, that is right."})
        first = socket.receive_json()

    assert first == {"type": "ack", "client_ref": "c1", "status": "received"}


def test_message_produces_block_update_and_chat(client: TestClient, llm: FakeLLM) -> None:
    session_id = _start(client)
    _answer(llm)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes, that is right."})
        ack, block, chat, coverage = _collect(socket, 4)

    assert ack["type"] == "ack"
    assert block["type"] == "block_update"
    assert block["seq"] == 1
    assert block["anchor"] == WEEKLY_SALES
    assert block["block"]["text"] == WORDING
    assert chat["type"] == "chat"
    assert chat["focus_anchor"] == WEEKLY_SALES
    assert coverage["type"] == "coverage"
    assert coverage["blocking"]["answered"] == 1


# --- an edit ---------------------------------------------------------------------


def test_edit_produces_block_update_without_llm(client: TestClient, llm: FakeLLM) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(
            {
                "type": "edit",
                "client_ref": "c1",
                "anchor": WEEKLY_SALES,
                "value": WORDING,
                "state": "confirmed",
            }
        )
        ack, block, coverage = _collect(socket, 3)

    assert ack["type"] == "ack"
    assert block["type"] == "block_update"
    assert block["block"]["state"] == NoteState.CONFIRMED
    assert coverage["type"] == "coverage"
    assert llm.call_count == 0


def test_sequence_numbers_strictly_increase_across_mixed_traffic(
    client: TestClient, llm: FakeLLM
) -> None:
    session_id = _start(client)
    _answer(llm, anchors=["shops.meaning"])

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(
            {"type": "edit", "client_ref": "e1", "anchor": WEEKLY_SALES, "value": WORDING}
        )
        first = _collect(socket, 3)
        socket.send_json({"type": "message", "client_ref": "m1", "text": "One row per shop."})
        second = _collect(socket, 4)

    updates = [
        frame["seq"] for frame in (*first, *second) if frame["type"] in {"block_update", "coverage"}
    ]
    assert updates == sorted(updates)
    assert updates[-1] == 2


# --- proposals -------------------------------------------------------------------


def test_proposal_then_confirm_commits(client: TestClient, llm: FakeLLM) -> None:
    session_id = _start(client)
    _answer(llm, anchors=[WEEKLY_SALES, "shops.meaning"])

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Both are per week."})
        _ack, proposal = _collect(socket, 2)

        socket.send_json(
            {
                "type": "confirm",
                "client_ref": "c2",
                "proposal_id": proposal["proposal_id"],
                "approved": True,
            }
        )
        frames = _collect(socket, 5)

    assert proposal["type"] == "proposal"
    assert proposal["requires_confirmation"] is True
    assert [frame["type"] for frame in frames[1:3]] == ["block_update", "block_update"]
    assert frames[-1]["blocking"]["answered"] == 2


def test_proposal_then_reject_leaves_state_unchanged(
    client: TestClient, llm: FakeLLM, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    _answer(llm, anchors=[WEEKLY_SALES, "shops.meaning"])
    before = api_runtime.get(session_id).active.working_copy.state

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Both are per week."})
        _ack, proposal = _collect(socket, 2)

        socket.send_json(
            {
                "type": "confirm",
                "client_ref": "c2",
                "proposal_id": proposal["proposal_id"],
                "approved": False,
                "reason": "Only the first one.",
            }
        )
        _collect(socket, 3)

    copy = api_runtime.get(session_id).active.working_copy
    assert copy.state == before
    assert len(copy.log) == 0


def test_confirming_something_that_is_not_waiting_is_an_error(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(
            {"type": "confirm", "client_ref": "c1", "proposal_id": "p-nope", "approved": True}
        )
        _ack, error = _collect(socket, 2)

    assert error["type"] == "error"
    assert error["code"] == "protocol_error"
    assert error["client_ref"] == "c1"


# --- undo ------------------------------------------------------------------------


def test_undo_puts_the_line_back(client: TestClient, llm: FakeLLM, api_runtime: Runtime) -> None:
    session_id = _start(client)
    _answer(llm)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes."})
        _collect(socket, 4)
        change_id = api_runtime.get(session_id).active.working_copy.log.entries[0].change_id

        socket.send_json({"type": "undo", "client_ref": "c2", "change_id": change_id})
        frames = _collect(socket, 4)

    assert [frame["type"] for frame in frames] == ["ack", "block_update", "chat", "coverage"]
    assert frames[1]["seq"] == 2
    note = api_runtime.get(session_id).active.working_copy.state.note_for
    assert note is not None


def test_undoing_something_that_never_happened_is_an_error(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "undo", "client_ref": "c1", "change_id": "nope"})
        _ack, error = _collect(socket, 2)

    assert error["type"] == "error"
    assert error["client_ref"] == "c1"


# --- protocol --------------------------------------------------------------------


def test_ping_is_answered(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "ping", "client_ref": "p1"})
        pong = socket.receive_json()

    assert pong == {"type": "pong", "client_ref": "p1"}


@pytest.mark.parametrize(
    "frame",
    [
        {"type": "nonsense", "client_ref": "c1"},
        {"client_ref": "c1"},
        {"type": "message", "client_ref": "c1"},
        {"type": "edit", "client_ref": "c1"},
        [],
    ],
)
def test_malformed_client_message_returns_error_not_crash(
    client: TestClient, frame: object
) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(frame)
        error = socket.receive_json()

        socket.send_json({"type": "ping", "client_ref": "still-here"})
        pong = socket.receive_json()

    assert error["type"] == "error"
    assert error["code"] == "protocol_error"
    assert pong["type"] == "pong", "the socket survives a bad frame"


def test_error_message_includes_client_ref(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c9"})
        error = socket.receive_json()

    assert error["client_ref"] == "c9"


def test_an_edit_to_a_line_that_is_not_addressable_is_an_error(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(
            {"type": "edit", "client_ref": "c1", "anchor": "Not An Anchor!", "value": "x"}
        )
        _ack, error = _collect(socket, 2)

    assert error["code"] == "invalid_anchor"


# --- teardown --------------------------------------------------------------------


def test_disconnect_cancels_autosave_task(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)
    assert api_runtime.get(session_id).active.autosave.running is True

    with _open(client, session_id) as socket:
        _drain_opening(socket)

    assert api_runtime.get(session_id).active.autosave.running is False


def test_the_agenda_moves_on_as_questions_are_answered(
    client: TestClient, llm: FakeLLM, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    first = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert first is not None
    _answer(llm)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes."})
        *_, coverage = _collect(socket, 4)

    assert coverage["next_question"]["question_id"] != first.question_id


def test_the_connection_register_knows_what_is_open(client: TestClient) -> None:
    session_id = _start(client)
    connections = client.app.state.connections  # type: ignore[attr-defined]

    assert session_id not in connections

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        assert session_id in connections

    assert session_id not in connections


def test_the_agent_records_the_question_it_asks_next(client: TestClient, llm: FakeLLM) -> None:
    """The transcript reads as a conversation, not only as the manager's half of it."""
    session_id = _start(client)
    _answer(llm)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "message", "client_ref": "c1", "text": "Yes."})
        _collect(socket, 4)

    said = client.get(f"/sessions/{session_id}/transcript").json()["utterances"]
    speakers = [entry["speaker"] for entry in said]
    kinds = [entry["kind"] for entry in said]

    assert speakers == ["manager", "agent", "agent"]
    assert kinds[-1] == "question", "the next question is on the record too"
    assert said[1]["seq"] == 1, "the reply is tied to the commit it explains"


def test_nothing_is_recorded_when_the_agenda_is_empty(
    client: TestClient, api_runtime: Runtime
) -> None:
    """With nothing left to ask, the turn ends without inventing a question."""
    session_id = _start(client)
    session = api_runtime.get(session_id)
    engine = session.active.engine

    while (question := next_question(session.active.working_copy.state)) is not None:
        engine.commit(
            engine.draft(
                anchors=(question.anchor,),
                question_deltas=(
                    mark_answered(session.active.working_copy.state, question.question_id),
                ),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json({"type": "ping", "client_ref": "p1"})
        socket.receive_json()

    said = client.get(f"/sessions/{session_id}/transcript").json()["utterances"]
    assert said == []


def test_an_open_socket_is_told_when_its_work_is_saved(client: TestClient) -> None:
    """The manager sees that their work is safe without having to ask."""
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain_opening(socket)
        socket.send_json(
            {"type": "edit", "client_ref": "e1", "anchor": WEEKLY_SALES, "value": WORDING}
        )
        _collect(socket, 3)

        client.post(f"/sessions/{session_id}/save")
        saved = socket.receive_json()

    assert saved["type"] == "saved"
    assert saved["seq"] == 1
    assert saved["at"]

"""A manager can set a question aside, and the reason follows it to the card."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from interview_agent.api.runtime import CardStatus, Runtime
from interview_agent.core.coverage_policy import next_question
from interview_agent.domain.questions import QuestionState
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}
REASON = "Priya owns the promotions calendar; she is on leave until the 12th."


def _start(client: TestClient) -> str:
    return str(
        client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR).json()[
            "session"
        ]["session_id"]
    )


def _open(client: TestClient, session_id: str) -> Any:
    return client.websocket_connect(f"/ws/sessions/{session_id}")


def _drain(socket: Any, count: int = 3) -> list[dict[str, Any]]:
    return [socket.receive_json() for _ in range(count)]


def test_deferring_takes_the_question_off_the_agenda(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    question = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert question is not None

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {
                "type": "defer",
                "client_ref": "d1",
                "question_id": question.question_id,
                "reason": REASON,
            }
        )
        ack, chat, coverage = _drain(socket)

    assert ack["type"] == "ack"
    assert "Set aside" in chat["text"]
    assert coverage["blocking"]["deferred"] == 1
    assert coverage["next_question"]["question_id"] != question.question_id


def test_a_deferred_question_keeps_its_reason(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)
    question = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert question is not None

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {
                "type": "defer",
                "client_ref": "d1",
                "question_id": question.question_id,
                "reason": REASON,
            }
        )
        _drain(socket)

    settled = api_runtime.get(session_id).active.working_copy.state.question(question.question_id)
    assert settled is not None
    assert settled.state is QuestionState.DEFERRED
    assert settled.deferred_reason == REASON


def test_deferring_goes_through_the_commit_path(client: TestClient, api_runtime: Runtime) -> None:
    session_id = _start(client)
    question = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert question is not None

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {
                "type": "defer",
                "client_ref": "d1",
                "question_id": question.question_id,
                "reason": REASON,
            }
        )
        _drain(socket)

    log = api_runtime.get(session_id).active.working_copy.log
    assert len(log) == 1
    assert log.entries[0].seq == 1
    assert log.entries[0].turn_id == "d1"
    assert REASON in log.entries[0].reason


def test_deferring_is_recorded_in_the_conversation(
    client: TestClient, api_runtime: Runtime
) -> None:
    session_id = _start(client)
    question = next_question(api_runtime.get(session_id).active.working_copy.state)
    assert question is not None

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {
                "type": "defer",
                "client_ref": "d1",
                "question_id": question.question_id,
                "reason": REASON,
            }
        )
        _drain(socket)

    said = client.get(f"/sessions/{session_id}/transcript").json()["utterances"]
    assert any(REASON in entry["text"] for entry in said)


def test_deferring_without_a_reason_is_refused(client: TestClient) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {"type": "defer", "client_ref": "d1", "question_id": "q:anything", "reason": ""}
        )
        error = socket.receive_json()

    assert error["type"] == "error"
    assert error["code"] == "protocol_error"


def test_deferring_a_question_that_is_not_on_the_agenda_is_an_error(
    client: TestClient,
) -> None:
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain(socket)
        socket.send_json(
            {
                "type": "defer",
                "client_ref": "d1",
                "question_id": "q:no.such_question",
                "reason": REASON,
            }
        )
        _ack, error = _drain(socket, 2)

    assert error["code"] == "protocol_error"
    assert error["client_ref"] == "d1"


def test_deferring_every_blocking_question_lets_the_session_finish(
    client: TestClient, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """Set aside is a real answer: it finishes, and the card says what was left."""
    session_id = _start(client)

    with _open(client, session_id) as socket:
        _drain(socket)
        while True:
            state = api_runtime.get(session_id).active.working_copy.state
            question = next((q for q in state.questions if q.blocking and not q.resolved), None)
            if question is None:
                break
            socket.send_json(
                {
                    "type": "defer",
                    "client_ref": f"d-{question.question_id}",
                    "question_id": question.question_id,
                    "reason": REASON,
                }
            )
            _drain(socket)

    finished = client.post(f"/sessions/{session_id}/finish")
    assert finished.status_code == 200

    deadline = 200
    while deadline and client.get(f"/sessions/{session_id}/card").json()["status"] != (
        CardStatus.READY
    ):
        deadline -= 1

    card = storage.documents["cards/beverages/v1"]
    assert len(card["open_items"]) == 7
    assert all(REASON in item for item in card["open_items"])

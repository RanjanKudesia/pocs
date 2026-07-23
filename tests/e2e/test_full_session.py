"""One session end to end, as a category manager would actually spend the hour."""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient

from interview_agent.agent.nodes.intake import TurnClassification
from interview_agent.agent.nodes.interpret import Interpretation
from interview_agent.agent.nodes.lookup import LookupChoice
from interview_agent.agent.nodes.reflect import Reflection
from interview_agent.agent.state import TurnKind
from interview_agent.api.runtime import CardStatus, Runtime
from interview_agent.core.commit import Override
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta
from interview_agent.domain.notes import NoteState
from interview_agent.domain.session import SessionStatus
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.fake_storage import FakeStorage

ACTOR = {"X-Actor": "alex.manager"}
SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")

ANSWERS = {
    "weekly_sales.meaning": "Each row is one product, in one shop, for one week.",
    "product_list.meaning": "One row for every drink we sell, whether or not it moved.",
    "shops.meaning": "One row per shop, including the ones we have since closed.",
}


def _frames(socket: Any, count: int) -> list[dict[str, Any]]:
    return [socket.receive_json() for _ in range(count)]


def _answer_three_questions(socket: Any, llm: FakeLLM) -> None:
    """The manager tells us what three of the tables mean."""
    for index, (anchor, wording) in enumerate(ANSWERS.items(), start=1):
        llm.queue(
            Interpretation(anchors=[anchor], text=wording, state="confirmed"),
            Reflection(line=f"Recorded what one row of {anchor.split('.')[0]} means."),
        )
        socket.send_json({"type": "message", "client_ref": f"a{index}", "text": wording})
        ack, block, chat, coverage = _frames(socket, 4)

        assert ack["type"] == "ack"
        assert block["block"]["text"] == wording
        assert chat["type"] == "chat"
        assert coverage["blocking"]["answered"] == index


def _edit_a_line_directly(socket: Any) -> None:
    """The manager rewrites one line themselves, without saying anything."""
    socket.send_json(
        {
            "type": "edit",
            "client_ref": "e1",
            "anchor": "summary.meaning",
            "value": "One row per figure we report each week, with last year alongside.",
            "state": "confirmed",
        }
    )
    _ack, block, _coverage = _frames(socket, 3)

    assert block["block"]["state"] == NoteState.CONFIRMED


def _ask_about_the_figures(socket: Any, llm: FakeLLM) -> None:
    """The manager asks us something, rather than the other way round."""
    llm.queue(
        TurnClassification(kind=TurnKind.LOOKUP_REQUEST, reason="asks about the figures"),
        LookupChoice(
            operation="list_missing_values",
            arguments={
                "from_table": "weekly_sales",
                "from_column": "product_code",
                "to_table": "product_list",
                "to_column": "product_code",
            },
        ),
    )
    socket.send_json(
        {
            "type": "message",
            "client_ref": "q1",
            "text": "Which product codes are missing from the product list?",
        }
    )
    answer = next(frame for frame in _frames(socket, 3) if frame["type"] == "chat")

    assert "47" in answer["text"]


def _override_the_missing_codes(session: Any) -> None:
    """The manager disagrees with the figures, and the disagreement is recorded."""
    engine = session.active.engine
    state = session.active.working_copy.state
    verdict = session.deps.checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )
    note = state.note_for(SALES_TO_PRODUCTS)
    assert note is not None

    engine.commit(
        engine.draft(
            anchors=(SALES_TO_PRODUCTS,),
            deltas=(
                NoteDelta(
                    anchor=SALES_TO_PRODUCTS,
                    before=note,
                    after=note.with_state(NoteState.CONFIRMED),
                ),
            ),
            question_deltas=(mark_answered(state, f"q:{SALES_TO_PRODUCTS}"),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
            override=Override(
                reason="Those 47 are discontinued lines we still hold history for.",
                evidence=verdict.evidence,
            ),
        )
    )


def _settle_the_rest(session: Any) -> None:
    """Whatever else is blocking gets answered, so the session can finish."""
    engine = session.active.engine

    while True:
        state = session.active.working_copy.state
        remaining = next((q for q in state.questions if q.blocking and not q.resolved), None)
        if remaining is None:
            return
        engine.commit(
            engine.draft(
                anchors=(remaining.anchor,),
                question_deltas=(mark_answered(state, remaining.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )


def _await_card(client: TestClient, session_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5.0
    card: dict[str, Any] = {}

    while time.monotonic() < deadline:
        card = client.get(f"/sessions/{session_id}/card").json()
        if card["status"] == CardStatus.READY:
            return card
        time.sleep(0.02)

    raise AssertionError(f"the card was never built: {card}")


def test_full_session_happy_path(
    client: TestClient, llm: FakeLLM, api_runtime: Runtime, storage: FakeStorage
) -> None:
    """Create, answer, edit, look up, override, save, finish, card."""
    created = client.post("/sessions", json={"category_id": "beverages"}, headers=ACTOR).json()
    session_id = created["session"]["session_id"]
    assert created["session"]["coverage"]["can_finish"] is False
    assert client.get(f"/sessions/{session_id}/document").json()["seq"] == 0

    with client.websocket_connect(f"/ws/sessions/{session_id}") as socket:
        _frames(socket, 2)

        _answer_three_questions(socket, llm)
        _edit_a_line_directly(socket)
        _ask_about_the_figures(socket, llm)

    session = api_runtime.get(session_id)
    assert session.active.working_copy.log.last_seq == 4, (
        "a lookup answers a question without changing the notes"
    )

    _override_the_missing_codes(session)
    _settle_the_rest(session)

    saved = client.post(f"/sessions/{session_id}/save").json()
    assert saved["seq"] == session.active.working_copy.log.last_seq
    assert f"sessions/{session_id}" in storage.documents

    finished = client.post(f"/sessions/{session_id}/finish").json()
    assert finished["status"] == SessionStatus.COMPLETE
    assert next_question(session.active.working_copy.state) is not None, (
        "optional questions are left on the table, and that is allowed"
    )

    card = storage.documents[str(_await_card(client, session_id)["location"])]
    meanings = {entry["anchor"]: entry for entry in card["meanings"]}

    for anchor, wording in ANSWERS.items():
        assert meanings[anchor]["text"] == wording
        assert meanings[anchor]["settled"] is True

    assert meanings["promotions.meaning"]["settled"] is False, "uncertainty survived"
    assert meanings["rel.promotions_to_sales.status"]["state"] == NoteState.OPEN

    changes = client.get(f"/sessions/{session_id}/changes").json()["changes"]
    assert [entry["seq"] for entry in changes] == list(range(1, len(changes) + 1))

    override = next(entry for entry in changes if entry["override_reason"])
    assert "discontinued" in override["override_reason"]

    entry = session.active.working_copy.log.find(override["change_id"])
    assert entry is not None
    assert entry.overridden_evidence is not None
    assert entry.overridden_evidence.metrics["missing_values"] == 47

    copy = session.active.working_copy
    assert copy.log.fold(copy.initial_state) == copy.state, "the log explains the final state"

"""Phase-3/4 tests: the WebSocket surface end to end (FakeLlm, memory store)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from starlette.testclient import TestClient

from refinement.api.app import create_app
from refinement.config import Settings
from refinement.llm.client import FakeLlm
from refinement.store.memory import MemorySessionStore

CARD: dict[str, Any] = {
    "formulas": {"margin": "(price - cost) / price"},
    "rules": [{"id": "healthy-margin", "condition": "margin >= 0.15"}],
}

INTAKE_CHANGE = json.dumps({"intent": "change", "reason": "edit"})
INTAKE_QUESTION = json.dumps({"intent": "question", "reason": "chat"})
GOOD_OPS = json.dumps(
    {
        "ops": [{"op": "replace", "path": "/rules/0/condition", "value": "margin >= 0.10"}],
        "summary": "Lowered the floor.",
    }
)
NO_CONFLICT = json.dumps({"conflict": False, "explanation": ""})
CONFLICT = json.dumps(
    {
        "conflict": True,
        "explanation": "affects margin users",
        "options": [{"id": "a", "label": "Do A", "instruction": "do A precisely"}],
    }
)


@pytest.fixture
def fake() -> FakeLlm:
    return FakeLlm()


@pytest.fixture
def client(fake: FakeLlm) -> TestClient:
    app = create_app(MemorySessionStore(), Settings(max_message_chars=50), llm=fake)
    return TestClient(app)


def make_session(client: TestClient) -> str:
    resp = client.post(
        "/sessions",
        json={
            "category": "bev",
            "model_card": CARD,
            "category_data": {},
            "report": {"items": [{"id": "f1", "problem": "fails"}]},
        },
    )
    assert resp.status_code == 201
    return str(resp.json()["session_id"])


def recv_until(ws: Any, type_: str, limit: int = 20) -> dict[str, Any]:
    seen = []
    for _ in range(limit):
        msg = ws.receive_json()
        seen.append(msg["type"])
        if msg["type"] == type_:
            return dict(msg)
    raise AssertionError(f"never received {type_}; saw {seen}")


def test_unknown_session_closes_with_error(client: TestClient) -> None:
    with client.websocket_connect("/sessions/ghost/ws") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "error" and msg["code"] == "session_not_found"


def test_state_snapshot_on_connect(client: TestClient) -> None:
    sid = make_session(client)
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        state = ws.receive_json()
        assert state["type"] == "state" and state["status"] == "ready"
        assert state["session"]["session_id"] == sid
        assert state["seq"] == 1


def test_question_turn_streams_over_ws(client: TestClient, fake: FakeLlm) -> None:
    sid = make_session(client)
    fake.replies = [INTAKE_QUESTION, "The margin formula divides by price."]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()  # snapshot
        ws.send_json({"type": "user_message", "text": "why does it fail?"})
        deltas: list[str] = []
        while True:
            msg = ws.receive_json()
            if msg["type"] == "assistant_delta":
                deltas.append(msg["text"])
            elif msg["type"] == "assistant_message":
                break
        assert "".join(deltas) == "The margin formula divides by price."
        ready = ws.receive_json()
        assert ready == {"seq": ready["seq"], "type": "state", "status": "ready"}


def test_change_turn_applies_and_rest_sees_it(client: TestClient, fake: FakeLlm) -> None:
    sid = make_session(client)
    fake.replies = [INTAKE_CHANGE, GOOD_OPS, NO_CONFLICT]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": "lower the floor"})
        applied = recv_until(ws, "patch_applied")
        assert applied["seq"] > 0 and applied["summary"] == "Lowered the floor."
        recv_until(ws, "state")
    card = client.get(f"/sessions/{sid}/card").json()["card"]
    assert card["rules"][0]["condition"] == "margin >= 0.10"
    assert client.get(f"/sessions/{sid}/patches").json()[0]["kind"] == "change"


def test_proposal_roundtrip_over_ws(client: TestClient, fake: FakeLlm) -> None:
    sid = make_session(client)
    fake.replies = [INTAKE_CHANGE, GOOD_OPS, CONFLICT]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": "lower the floor"})
        proposal = recv_until(ws, "proposal")
        assert [o["id"] for o in proposal["options"]] == ["a", "proceed", "cancel"]
        recv_until(ws, "state")

        fake.replies = [GOOD_OPS, NO_CONFLICT]
        ws.send_json(
            {"type": "proposal_answer", "proposal_id": proposal["proposal_id"], "option_id": "a"}
        )
        assert recv_until(ws, "patch_applied")["summary"] == "Lowered the floor."


def test_pending_proposal_in_snapshot_after_reconnect(client: TestClient, fake: FakeLlm) -> None:
    sid = make_session(client)
    fake.replies = [INTAKE_CHANGE, GOOD_OPS, CONFLICT]
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": "lower the floor"})
        pid = recv_until(ws, "proposal")["proposal_id"]
        recv_until(ws, "state")
    # reconnect: the MCQ survives (PLAN.md 4.4) and is offered again
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        snapshot = ws.receive_json()
        assert snapshot["pending_proposal"]["proposal_id"] == pid


def test_bad_messages_get_typed_errors(client: TestClient) -> None:
    sid = make_session(client)
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "mystery"})
        assert ws.receive_json()["code"] == "bad_message"
        ws.send_json({"type": "user_message", "text": ""})
        assert ws.receive_json()["code"] == "bad_message"
        ws.send_json({"type": "user_message", "text": "x" * 51})
        assert ws.receive_json()["code"] == "message_too_long"


def test_invalid_json_frame_keeps_connection_alive(client: TestClient) -> None:
    sid = make_session(client)
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_text("this is not json {")
        assert ws.receive_json()["code"] == "bad_message"
        ws.send_json({"type": "user_message", "text": "x" * 51})  # still alive
        assert ws.receive_json()["code"] == "message_too_long"


def test_llm_unconfigured_is_degraded_not_dead(client: TestClient) -> None:
    # note: `client` here has a FakeLlm with no replies -> use a fresh app without llm
    app = create_app(MemorySessionStore(), Settings())
    c = TestClient(app)
    sid = make_session(c)
    with c.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": "hello"})
        err = recv_until(ws, "error")
        assert err["code"] == "llm_unavailable"
    # REST reads keep working (degraded mode)
    assert c.get(f"/sessions/{sid}/card").status_code == 200


def test_checkpoint_broadcasts_to_connected_ws(client: TestClient) -> None:
    sid = make_session(client)
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        assert client.post(f"/sessions/{sid}/checkpoints").status_code == 201
        note = ws.receive_json()
        assert note["type"] == "checkpoint_created" and note["version"] == 2


def test_report_broadcasts_to_connected_ws(client: TestClient) -> None:
    sid = make_session(client)
    with client.websocket_connect(f"/sessions/{sid}/ws") as ws:
        ws.receive_json()
        assert client.post(f"/sessions/{sid}/report", json={"items": []}).status_code == 202
        note = ws.receive_json()
        assert note["type"] == "report_received" and note["report"] == 2

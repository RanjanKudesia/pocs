"""Phase-2 tests: the REST surface end to end (memory store)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from refinement.api.app import create_app
from refinement.api.locks import SessionLocks
from refinement.config import Settings
from refinement.engine import apply_change
from refinement.store.memory import MemorySessionStore

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
CARD: dict[str, Any] = json.loads((FIXTURES / "MODEL_CARD.sample.json").read_text())
DATA: dict[str, Any] = json.loads((FIXTURES / "CATEGORY_DATA.sample.json").read_text())
REPORT: dict[str, Any] = {"items": [{"id": "f1", "problem": "min-order rule fails"}]}


@pytest.fixture
def store() -> MemorySessionStore:
    return MemorySessionStore()


@pytest.fixture
def locks() -> SessionLocks:
    return SessionLocks()


@pytest.fixture
async def client(store: MemorySessionStore, locks: SessionLocks) -> AsyncIterator[AsyncClient]:
    app = create_app(store, Settings(checkpoint_lock_timeout_s=0.1), locks)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def create_session(client: AsyncClient) -> str:
    resp = await client.post(
        "/sessions",
        json={"category": "beverages", "model_card": CARD, "category_data": DATA, "report": REPORT},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["version"] == 1
    return str(body["session_id"])


async def seed_patch(store: MemorySessionStore, session_id: str) -> None:
    """Simulate the agent applying a patch (no REST write endpoint by design)."""
    draft = await store.get_draft(session_id)
    meta = await store.get_meta(session_id)
    new_draft, patch = apply_change(
        draft,
        [{"op": "replace", "path": "/rules/0/condition", "value": "quantity >= 5"}],
        seq=meta.patch_count + 1,
        rationale="user asked to lower the minimum order",
        source_message_id="msg-7",
        now=datetime.now(UTC),
    )
    await store.record_patch(session_id, new_draft, patch, expected_revision=draft.revision)


# -------------------------------------------------------------------- lifecycle


async def test_full_flow(client: AsyncClient, store: MemorySessionStore) -> None:
    sid = await create_session(client)

    # listing + meta
    assert (await client.get("/sessions")).json()[0]["session_id"] == sid
    meta = (await client.get(f"/sessions/{sid}")).json()
    assert meta["version_count"] == 1 and meta["patch_count"] == 0

    # card reads
    assert (await client.get(f"/sessions/{sid}/card")).json()["card"] == CARD
    assert (await client.get(f"/sessions/{sid}/card", params={"version": "1"})).json()[
        "card"
    ] == CARD

    # agent applies a patch -> draft differs from v1
    await seed_patch(store, sid)
    draft_card = (await client.get(f"/sessions/{sid}/card")).json()["card"]
    assert draft_card["rules"][0]["condition"] == "quantity >= 5"

    diff = (await client.get(f"/sessions/{sid}/diff", params={"from": "1"})).json()
    assert diff["ops"] == [
        {"op": "replace", "path": "/rules/0/condition", "value": "quantity >= 5"}
    ]

    patches = (await client.get(f"/sessions/{sid}/patches")).json()
    assert len(patches) == 1 and patches[0]["source_message_id"] == "msg-7"

    # FE clicks validate -> checkpoint v2
    cp = await client.post(f"/sessions/{sid}/checkpoints")
    assert cp.status_code == 201 and cp.json()["version"] == 2
    assert (await client.get(f"/sessions/{sid}/versions")).json()[-1]["version"] == 2
    assert (await client.get(f"/sessions/{sid}/diff", params={"from": "2", "to": "draft"})).json()[
        "ops"
    ] == []

    # validation produces a new report
    rp = await client.post(f"/sessions/{sid}/report", json={"items": []})
    assert rp.status_code == 202 and rp.json() == {"report": 2}
    assert (await client.get(f"/sessions/{sid}/report")).json() == {"items": []}
    assert (await client.get(f"/sessions/{sid}/report", params={"n": "1"})).json() == REPORT


# ----------------------------------------------------------------------- errors


async def test_unknown_session_is_404(client: AsyncClient) -> None:
    for method, url in [
        ("GET", "/sessions/nope"),
        ("GET", "/sessions/nope/card"),
        ("GET", "/sessions/nope/patches"),
        ("POST", "/sessions/nope/checkpoints"),
    ]:
        resp = await client.request(method, url)
        assert resp.status_code == 404, (method, url, resp.status_code)
    resp = await client.post("/sessions/nope/report", json={})
    assert resp.status_code == 404


async def test_unknown_version_is_404_and_bad_ref_is_422(client: AsyncClient) -> None:
    sid = await create_session(client)
    assert (await client.get(f"/sessions/{sid}/card", params={"version": "9"})).status_code == 404
    assert (await client.get(f"/sessions/{sid}/card", params={"version": "vX"})).status_code == 422
    assert (await client.get(f"/sessions/{sid}/card", params={"version": "0"})).status_code == 422


async def test_oversized_document_is_413(store: MemorySessionStore, locks: SessionLocks) -> None:
    app = create_app(store, Settings(max_document_bytes=100), locks)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        resp = await client.post(
            "/sessions",
            json={
                "category": "x",
                "model_card": {"big": "y" * 200},
                "category_data": {},
                "report": {},
            },
        )
        assert resp.status_code == 413
        assert "model_card" in resp.json()["detail"]


async def test_invalid_body_is_422(client: AsyncClient) -> None:
    resp = await client.post("/sessions", json={"category": ""})
    assert resp.status_code == 422


# ---------------------------------------------------------- idempotency + locks


async def test_checkpoint_idempotency_key(client: AsyncClient) -> None:
    sid = await create_session(client)
    headers = {"Idempotency-Key": "validate-click-1"}
    v1 = (await client.post(f"/sessions/{sid}/checkpoints", headers=headers)).json()["version"]
    v2 = (await client.post(f"/sessions/{sid}/checkpoints", headers=headers)).json()["version"]
    assert (v1, v2) == (2, 2)
    assert (await client.get(f"/sessions/{sid}")).json()["version_count"] == 2


async def test_report_idempotency_key(client: AsyncClient) -> None:
    sid = await create_session(client)
    headers = {"Idempotency-Key": "run-42"}
    n1 = (await client.post(f"/sessions/{sid}/report", json={"a": 1}, headers=headers)).json()
    n2 = (await client.post(f"/sessions/{sid}/report", json={"a": 1}, headers=headers)).json()
    assert n1 == n2 == {"report": 2}


async def test_checkpoint_during_turn_is_409(client: AsyncClient, locks: SessionLocks) -> None:
    sid = await create_session(client)
    # simulate an in-flight agent turn holding the session lock
    async with locks.acquire(sid, timeout=1):
        resp = await client.post(f"/sessions/{sid}/checkpoints")
    assert resp.status_code == 409
    assert resp.json()["error"] == "turn_in_progress"
    # once the turn ends, checkpoint succeeds
    assert (await client.post(f"/sessions/{sid}/checkpoints")).status_code == 201


async def test_concurrent_checkpoints_serialize(client: AsyncClient) -> None:
    sid = await create_session(client)
    results = await asyncio.gather(
        client.post(f"/sessions/{sid}/checkpoints"),
        client.post(f"/sessions/{sid}/checkpoints"),
    )
    versions = sorted(r.json()["version"] for r in results)
    assert versions == [2, 3]  # serialized, not clobbered


# ----------------------------------------------------------------------- health


async def test_get_category_data(client: AsyncClient) -> None:
    sid = await create_session(client)
    resp = await client.get(f"/sessions/{sid}/data")
    assert resp.status_code == 200 and resp.json() == DATA
    assert (await client.get("/sessions/nope/data")).status_code == 404


async def test_bad_report_param_is_422(client: AsyncClient) -> None:
    sid = await create_session(client)
    assert (await client.get(f"/sessions/{sid}/report", params={"n": "abc"})).status_code == 422


async def test_health_and_ready(client: AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).json() == {"status": "ready"}

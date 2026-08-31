"""Phase-2 tests: both store backends against one shared suite.

MemorySessionStore and DynamoSessionStore (under moto) must be behaviorally
identical -- conditional writes, idempotency, audit ordering, errors.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from moto import mock_aws

from refinement.engine import apply_change
from refinement.store.base import (
    ReportNotFound,
    RevisionConflict,
    SessionAlreadyExists,
    SessionNotFound,
    SessionStore,
    VersionNotFound,
)
from refinement.store.dynamo import DynamoSessionStore, create_table
from refinement.store.memory import MemorySessionStore

NOW = datetime(2026, 8, 29, 12, 0, 0, tzinfo=UTC)

CARD: dict[str, Any] = {"formulas": {"m": "(p - c) / p"}, "rules": [{"id": "r1"}]}
DATA: dict[str, Any] = {"products": [{"sku": "X", "price": 10}]}
REPORT: dict[str, Any] = {"items": [{"id": "f1", "problem": "margin wrong"}]}


@pytest.fixture(params=["memory", "dynamo"])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[SessionStore]:
    if request.param == "memory":
        yield MemorySessionStore()
        return
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        create_table(client, "refinement-test")
        yield DynamoSessionStore(client, "refinement-test")


async def make_session(store: SessionStore, session_id: str = "s1") -> None:
    await store.create_session(
        session_id=session_id,
        category="beverages",
        model_card=CARD,
        category_data=DATA,
        report=REPORT,
        now=NOW,
    )


async def apply_one(
    store: SessionStore, session_id: str, ops: list[dict[str, Any]], rationale: str = "r"
) -> None:
    """The service-layer dance: load draft, apply via engine, persist conditionally."""
    draft = await store.get_draft(session_id)
    meta = await store.get_meta(session_id)
    new_draft, patch = apply_change(
        draft,
        ops,
        seq=meta.patch_count + 1,
        rationale=rationale,
        source_message_id=None,
        now=NOW,
    )
    await store.record_patch(session_id, new_draft, patch, expected_revision=draft.revision)


# ------------------------------------------------------------------- lifecycle


async def test_create_and_read_back(store: SessionStore) -> None:
    await make_session(store)
    meta = await store.get_meta("s1")
    assert meta.category == "beverages"
    assert (
        meta.version_count,
        meta.draft_revision,
        meta.patch_count,
        meta.report_count,
        meta.message_count,
    ) == (1, 1, 0, 1, 0)
    assert await store.get_card("s1", 1) == CARD
    assert await store.get_card("s1", "draft") == CARD
    assert await store.get_category_data("s1") == DATA
    assert await store.get_report("s1", "latest") == REPORT
    assert [m.session_id for m in await store.list_sessions()] == ["s1"]


async def test_duplicate_session_id_rejected(store: SessionStore) -> None:
    await make_session(store)
    with pytest.raises(SessionAlreadyExists):
        await make_session(store)


async def test_unknown_session_raises(store: SessionStore) -> None:
    for coro in (
        store.get_meta("nope"),
        store.get_card("nope", "draft"),
        store.get_draft("nope"),
        store.list_patches("nope"),
        store.get_report("nope", "latest"),
    ):
        with pytest.raises(SessionNotFound):
            await coro


async def test_unknown_version_and_report(store: SessionStore) -> None:
    await make_session(store)
    with pytest.raises(VersionNotFound):
        await store.get_card("s1", 7)
    with pytest.raises(ReportNotFound):
        await store.get_report("s1", 7)


# ----------------------------------------------------------- patches + locking


async def test_record_patch_persists_draft_and_audit(store: SessionStore) -> None:
    await make_session(store)
    await apply_one(store, "s1", [{"op": "add", "path": "/formulas/t", "value": "x"}], "add t")
    draft = await store.get_draft("s1")
    assert draft.card["formulas"]["t"] == "x"
    assert draft.revision == 2 and draft.base_version == 1
    assert [p.seq for p in draft.patches] == [1]
    audit = await store.list_patches("s1")
    assert len(audit) == 1 and audit[0].rationale == "add t"
    assert (await store.get_meta("s1")).patch_count == 1
    # v1 is untouched
    assert await store.get_card("s1", 1) == CARD


async def test_stale_revision_conflicts_and_changes_nothing(store: SessionStore) -> None:
    await make_session(store)
    draft = await store.get_draft("s1")
    new_draft, patch = apply_change(
        draft,
        [{"op": "add", "path": "/x", "value": 1}],
        seq=1,
        rationale="r",
        source_message_id=None,
        now=NOW,
    )
    with pytest.raises(RevisionConflict):
        await store.record_patch("s1", new_draft, patch, expected_revision=99)
    assert (await store.get_draft("s1")).card == CARD
    assert await store.list_patches("s1") == []


async def test_lost_race_second_writer_conflicts(store: SessionStore) -> None:
    await make_session(store)
    stale = await store.get_draft("s1")
    await apply_one(store, "s1", [{"op": "add", "path": "/a", "value": 1}])
    # a second actor still holding the old draft tries to write
    new_draft, patch = apply_change(
        stale,
        [{"op": "add", "path": "/b", "value": 2}],
        seq=1,
        rationale="r",
        source_message_id=None,
        now=NOW,
    )
    with pytest.raises(RevisionConflict):
        await store.record_patch("s1", new_draft, patch, expected_revision=stale.revision)
    assert "b" not in (await store.get_draft("s1")).card


# ------------------------------------------------------------------ checkpoints


async def test_checkpoint_freezes_and_resets_window(store: SessionStore) -> None:
    await make_session(store)
    await apply_one(store, "s1", [{"op": "add", "path": "/formulas/t", "value": "x"}])
    version, card = await store.create_checkpoint("s1", idempotency_key=None, now=NOW)
    assert version == 2 and card["formulas"]["t"] == "x"
    assert await store.get_card("s1", 2) == card
    draft = await store.get_draft("s1")
    assert draft.base_version == 2 and draft.patches == () and draft.card == card
    assert [v.version for v in await store.list_versions("s1")] == [1, 2]
    # audit survives the checkpoint
    assert len(await store.list_patches("s1")) == 1


async def test_checkpoint_idempotency(store: SessionStore) -> None:
    await make_session(store)
    v1, _ = await store.create_checkpoint("s1", idempotency_key="click-1", now=NOW)
    v2, _ = await store.create_checkpoint("s1", idempotency_key="click-1", now=NOW)
    assert (v1, v2) == (2, 2)
    assert (await store.get_meta("s1")).version_count == 2
    v3, _ = await store.create_checkpoint("s1", idempotency_key="click-2", now=NOW)
    assert v3 == 3


async def test_patch_seq_continues_across_checkpoints(store: SessionStore) -> None:
    await make_session(store)
    await apply_one(store, "s1", [{"op": "add", "path": "/a", "value": 1}])
    await store.create_checkpoint("s1", idempotency_key=None, now=NOW)
    await apply_one(store, "s1", [{"op": "add", "path": "/b", "value": 2}])
    assert [p.seq for p in await store.list_patches("s1")] == [1, 2]
    draft = await store.get_draft("s1")
    assert [p.seq for p in draft.patches] == [2]  # window holds only post-checkpoint


# --------------------------------------------------------------------- reports


async def test_add_report_and_idempotency(store: SessionStore) -> None:
    await make_session(store)
    r2 = {"items": [{"id": "f2"}]}
    n = await store.add_report("s1", r2, idempotency_key="run-9", now=NOW)
    again = await store.add_report("s1", {"ignored": True}, idempotency_key="run-9", now=NOW)
    assert (n, again) == (2, 2)
    assert await store.get_report("s1", "latest") == r2
    assert await store.get_report("s1", 1) == REPORT
    assert (await store.get_meta("s1")).report_count == 2


async def test_ping(store: SessionStore) -> None:
    await store.ping()


async def test_put_category_data_roundtrip(store: SessionStore) -> None:
    # phase-2 primitive: replace data wholesale (no draft/version machinery yet)
    await make_session(store)
    new_data = {"products": [{"sku": "Y", "price": 99}]}
    await store.put_category_data("s1", new_data)
    assert await store.get_category_data("s1") == new_data
    with pytest.raises(SessionNotFound):
        await store.put_category_data("nope", {})


# ------------------------------------------------------- messages + agent state


async def test_messages_append_and_list(store: SessionStore) -> None:
    await make_session(store)
    s1 = await store.append_message("s1", {"role": "user", "text": "hi"}, now=NOW)
    s2 = await store.append_message("s1", {"role": "assistant", "text": "hello"}, now=NOW)
    assert (s1, s2) == (1, 2)
    msgs = await store.list_messages("s1")
    assert [m["seq"] for m in msgs] == [1, 2]
    assert msgs[0]["body"] == {"role": "user", "text": "hi"}
    assert (await store.get_meta("s1")).message_count == 2


async def test_messages_unknown_session(store: SessionStore) -> None:
    with pytest.raises(SessionNotFound):
        await store.append_message("nope", {}, now=NOW)
    with pytest.raises(SessionNotFound):
        await store.list_messages("nope")


async def test_agent_state_roundtrip(store: SessionStore) -> None:
    await make_session(store)
    assert await store.get_agent_state("s1") == {}
    state = {"pending_proposal": {"id": "p1"}, "report_items": {"f1": {"fails": 2}}}
    await store.put_agent_state("s1", state)
    assert await store.get_agent_state("s1") == state
    await store.put_agent_state("s1", {})
    assert await store.get_agent_state("s1") == {}


async def test_agent_state_unknown_session(store: SessionStore) -> None:
    with pytest.raises(SessionNotFound):
        await store.get_agent_state("nope")
    with pytest.raises(SessionNotFound):
        await store.put_agent_state("nope", {})

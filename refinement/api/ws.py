"""WebSocket surface: /sessions/{id}/ws (PLAN.md 7.2).

Envelopes carry a per-connection seq. Turns are serialized per session via the
same SessionLocks the checkpoint endpoint uses (PLAN.md 4.4): a message that
arrives mid-turn waits its turn; the client is told `state: busy` first.

Rendering contract for the FE: the `text` of `assistant_delta` /
`assistant_message` and the `question` of `proposal` are **markdown** (tables,
code blocks, headers, emphasis) and should be rendered like a Claude chat
reply, streaming deltas into the same bubble. Option labels are plain text.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, Literal

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from refinement.agent.service import TurnService
from refinement.api.locks import SessionLocks
from refinement.engine.model import Json
from refinement.store.base import SessionNotFound, SessionStore


class UserMessage(BaseModel):
    type: Literal["user_message"]
    text: str = Field(min_length=1)


class ProposalAnswer(BaseModel):
    type: Literal["proposal_answer"]
    proposal_id: str
    option_id: str | None = None
    text: str | None = None


class ConnectionRegistry:
    """Live sockets per session -- single-instance convenience (PLAN.md 7.4):
    rebuildable from nothing, never a source of truth."""

    def __init__(self) -> None:
        self._by_session: defaultdict[str, set[Connection]] = defaultdict(set)

    def add(self, session_id: str, conn: Connection) -> None:
        self._by_session[session_id].add(conn)

    def remove(self, session_id: str, conn: Connection) -> None:
        self._by_session[session_id].discard(conn)

    async def broadcast(self, session_id: str, event: dict[str, Json]) -> None:
        for conn in list(self._by_session[session_id]):
            try:
                await conn.send(event)
            except Exception:
                self._by_session[session_id].discard(conn)


class Connection:
    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._seq = 0
        self._send_lock = asyncio.Lock()

    async def send(self, event: dict[str, Json]) -> None:
        async with self._send_lock:  # turn emits and broadcasts may interleave
            self._seq += 1
            await self._ws.send_json({"seq": self._seq, **event})


async def handle_ws(
    ws: WebSocket,
    session_id: str,
    *,
    store: SessionStore,
    service: TurnService,
    locks: SessionLocks,
    registry: ConnectionRegistry,
    max_message_chars: int,
) -> None:
    await ws.accept()
    conn = Connection(ws)
    try:
        meta = await store.get_meta(session_id)
    except SessionNotFound:
        await conn.send({"type": "error", "code": "session_not_found", "detail": session_id})
        await ws.close(code=4404)
        return

    registry.add(session_id, conn)
    try:
        agent_state = await store.get_agent_state(session_id)
        snapshot: dict[str, Json] = {
            "type": "state",
            "status": "ready",
            "session": {
                "session_id": meta.session_id,
                "category": meta.category,
                "version_count": meta.version_count,
                "patch_count": meta.patch_count,
                "report_count": meta.report_count,
                "message_count": meta.message_count,
            },
        }
        if pending := agent_state.get("pending_proposal"):
            snapshot["pending_proposal"] = {
                "proposal_id": pending.get("id"),
                "question": pending.get("question"),
                "options": [
                    {"id": o.get("id"), "label": o.get("label")} for o in pending.get("options", [])
                ],
            }
        await conn.send(snapshot)

        while True:
            try:
                raw: Any = await ws.receive_json()
            except WebSocketDisconnect:
                raise
            except (ValueError, KeyError):  # invalid JSON or a binary frame
                await conn.send(
                    {"type": "error", "code": "bad_message", "detail": "frame is not valid JSON"}
                )
                continue
            msg = _parse(raw)
            if isinstance(msg, str):
                await conn.send({"type": "error", "code": "bad_message", "detail": msg})
                continue
            if isinstance(msg, UserMessage) and len(msg.text) > max_message_chars:
                await conn.send(
                    {
                        "type": "error",
                        "code": "message_too_long",
                        "detail": f"limit is {max_message_chars} characters",
                    }
                )
                continue

            lock = locks.lock(session_id)
            if lock.locked():
                await conn.send({"type": "state", "status": "busy"})
            async with lock:
                if isinstance(msg, UserMessage):
                    await service.run_user_message(session_id, msg.text, conn.send)
                else:
                    await service.run_proposal_answer(
                        session_id, msg.proposal_id, msg.option_id, msg.text, conn.send
                    )
            await conn.send({"type": "state", "status": "ready"})
    except WebSocketDisconnect:
        pass
    finally:
        registry.remove(session_id, conn)


def _parse(raw: Any) -> UserMessage | ProposalAnswer | str:
    if not isinstance(raw, dict):
        return "expected a JSON object"
    kind = raw.get("type")
    try:
        if kind == "user_message":
            return UserMessage.model_validate(raw)
        if kind == "proposal_answer":
            return ProposalAnswer.model_validate(raw)
    except ValidationError as exc:
        return f"invalid {kind}: {exc.errors()[0].get('msg', 'validation error')}"
    return f"unknown message type {kind!r}"

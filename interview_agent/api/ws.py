"""The turn channel. One socket per session, and an ack before any model work begins."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ValidationError

from interview_agent.adapters.clock_system import SystemClock
from interview_agent.agent.state import DirectEdit, TurnState
from interview_agent.api.runtime import Runtime, SessionRuntime
from interview_agent.api.schemas import (
    ClientConfirm,
    ClientDefer,
    ClientEdit,
    ClientFrame,
    ClientMessage,
    ClientPing,
    ClientUndo,
    CoverageCountsResponse,
    QuestionResponse,
    ServerAck,
    ServerBlockUpdate,
    ServerChat,
    ServerCoverage,
    ServerDocument,
    ServerError,
    ServerHeartbeat,
    ServerPong,
    ServerProposal,
    ServerSaved,
    ServerTranscript,
)
from interview_agent.core.coverage_policy import coverage, mark_deferred, next_question
from interview_agent.core.renderer import NoteBlock, render
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.domain.session import SessionState
from interview_agent.domain.transcript import Speaker, Utterance, UtteranceKind
from interview_agent.errors import (
    ConnectionAlreadyOpenError,
    InterviewAgentError,
    InvalidAnchorError,
    MessageTooLargeError,
    ProtocolError,
    RateLimitedError,
    TurnTimedOutError,
)
from interview_agent.logging import bind_correlation, clear_correlation, get_logger
from interview_agent.ports.clock import ClockPort

log = get_logger(__name__)

router = APIRouter(tags=["turns"])

REJECT_CODE = 4409
"""Close code for a second socket on a session that already has one."""

DEFAULT_MAX_MESSAGE_BYTES = 32_768
DEFAULT_RATE_LIMIT_PER_MINUTE = 60
DEFAULT_HEARTBEAT_S = 30.0
DEFAULT_MISSED_HEARTBEATS = 3
DEFAULT_TURN_TIMEOUT_S = 120.0
WINDOW_S = 60.0

IDLE_CODE = 4408
"""Close code for a socket that stopped answering."""


class RateLimiter:
    """A sliding window per session, so one runaway client cannot take the service down."""

    def __init__(self, *, per_minute: int, clock: ClockPort) -> None:
        """Allow ``per_minute`` turns in any sixty seconds."""
        self._per_minute = per_minute
        self._clock = clock
        self._taken: deque[datetime] = deque()

    def take(self) -> None:
        """Record a turn.

        Raises:
            RateLimitedError: if the session has already had its allowance.
        """
        now = self._clock.now()
        cutoff = now - timedelta(seconds=WINDOW_S)

        while self._taken and self._taken[0] < cutoff:
            self._taken.popleft()

        if len(self._taken) >= self._per_minute:
            raise RateLimitedError(
                "That is more than this session can take in a minute. Please slow down.",
                details={"per_minute": self._per_minute},
            )

        self._taken.append(now)


class ConnectionRegister:
    """Which sessions currently have a socket. One each, no more."""

    def __init__(self) -> None:
        """Start with nothing connected."""
        self._open: set[str] = set()

    def claim(self, session_id: str) -> None:
        """Take the one connection slot for a session.

        Raises:
            ConnectionAlreadyOpenError: if something already holds it.
        """
        if session_id in self._open:
            raise ConnectionAlreadyOpenError(
                "This session is already open in another window.",
                details={"session_id": session_id},
            )
        self._open.add(session_id)

    def release(self, session_id: str) -> None:
        """Give the slot back."""
        self._open.discard(session_id)

    def __contains__(self, session_id: object) -> bool:
        """Whether a session currently holds a socket."""
        return session_id in self._open


class SessionChannel:
    """One manager, one session, one socket, for as long as it lasts."""

    def __init__(
        self,
        socket: WebSocket,
        runtime: Runtime,
        session: SessionRuntime,
        *,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE,
        heartbeat_s: float = DEFAULT_HEARTBEAT_S,
        missed_heartbeats: int = DEFAULT_MISSED_HEARTBEATS,
        turn_timeout_s: float = DEFAULT_TURN_TIMEOUT_S,
        clock: ClockPort | None = None,
    ) -> None:
        """Bind the channel to the socket and the session it speaks for."""
        self._socket = socket
        self._runtime = runtime
        self._session = session
        self._threads: dict[str, str] = {}
        self._max_message_bytes = max_message_bytes
        self._heartbeat_s = heartbeat_s
        self._missed_heartbeats = missed_heartbeats
        self._turn_timeout_s = turn_timeout_s
        self._limiter = RateLimiter(per_minute=rate_limit_per_minute, clock=clock or SystemClock())
        self._in_flight = 0

    async def announce_saved(self, at: datetime, seq: int) -> None:
        """Tell the client its work is safely written."""
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await self._send(ServerSaved(at=at, seq=seq))

    async def run(self) -> None:
        """Send the document, then answer whatever arrives until the socket closes."""
        await self._send(ServerDocument(seq=self._seq(), document=render(self._state())))
        await self._send(
            ServerTranscript(
                utterances=tuple(
                    said.model_dump(mode="json")
                    for said in self._session.active.working_copy.transcript.entries
                )
            )
        )
        await self._send_coverage()

        missed = 0

        while True:
            try:
                frame = await asyncio.wait_for(
                    self._socket.receive_text(), timeout=self._heartbeat_s
                )
            except TimeoutError:
                missed += 1
                if missed >= self._missed_heartbeats:
                    await self._close_idle()
                    return
                # Quiet, not gone: say so, and give the client another interval.
                await self._send(ServerHeartbeat(seq=self._seq()))
                continue
            except WebSocketDisconnect:
                return

            missed = 0
            await self._handle_text(frame)

    async def _close_idle(self) -> None:
        """Let go of a socket that has stopped answering, so the session is not stuck.

        One connection per session means a half-open socket would otherwise hold the
        slot until the process restarted.
        """
        log.info("socket.idle", session_id=self._session.session_id)

        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await self._socket.close(code=IDLE_CODE, reason="idle")

    @property
    def in_flight(self) -> int:
        """How many turns are part-way through. Shutdown waits for these."""
        return self._in_flight

    async def _handle_text(self, frame: str) -> None:
        if len(frame.encode("utf-8")) > self._max_message_bytes:
            await self._send_error(
                MessageTooLargeError(
                    "That message is larger than this session will read.",
                    details={"limit_bytes": self._max_message_bytes},
                ),
                client_ref=None,
            )
            return

        try:
            raw = json.loads(frame)
        except ValueError:
            await self._send_error(ProtocolError("That message is not JSON."), client_ref=None)
            return

        await self._handle(raw)

    # --- one inbound frame --------------------------------------------------------

    async def _handle(self, raw: object) -> None:
        try:
            frame = ClientFrame(frame=raw).frame
        except ValidationError as exc:
            await self._send_error(
                ProtocolError(
                    "That message is not one this session understands.",
                    details={"problems": exc.error_count()},
                ),
                client_ref=_client_ref_of(raw),
            )
            return

        if isinstance(frame, ClientPing):
            await self._send(ServerPong(client_ref=frame.client_ref))
            return

        # Non-negotiable: the ack goes out before any work, so a line can start
        # settling on screen the instant the manager stops typing.
        await self._send(ServerAck(client_ref=frame.client_ref))

        try:
            self._limiter.take()
        except RateLimitedError as exc:
            await self._send_error(exc, client_ref=frame.client_ref)
            return

        self._in_flight += 1
        try:
            with _turn_context(self._session.session_id):
                await asyncio.wait_for(self._dispatch(frame), timeout=self._turn_timeout_s)
        except TimeoutError:
            # The turn is abandoned, not the session: nothing was committed, and the
            # manager gets to try again rather than watching a dead screen.
            log.warning("turn.timed_out", session_id=self._session.session_id)
            await self._send_error(
                TurnTimedOutError(
                    "That took too long, so I have stopped waiting for it. "
                    "Nothing was recorded — please try again.",
                    details={"timeout_s": self._turn_timeout_s},
                ),
                client_ref=frame.client_ref,
            )
        except InterviewAgentError as exc:
            await self._send_error(exc, client_ref=frame.client_ref)
        finally:
            self._in_flight -= 1

    async def _dispatch(
        self, frame: ClientMessage | ClientEdit | ClientConfirm | ClientUndo | ClientDefer
    ) -> None:
        if isinstance(frame, ClientMessage):
            await self._on_message(frame)
        elif isinstance(frame, ClientEdit):
            await self._on_edit(frame)
        elif isinstance(frame, ClientConfirm):
            await self._on_confirm(frame)
        elif isinstance(frame, ClientDefer):
            await self._on_defer(frame)
        else:
            await self._on_undo(frame)

    # --- the four things a manager can do ------------------------------------------

    async def _on_message(self, frame: ClientMessage) -> None:
        thread = self._thread_for(frame.client_ref)
        self._say(Speaker.MANAGER, UtteranceKind.MESSAGE, frame.text, turn_id=frame.client_ref)
        turn = self._turn(frame.client_ref, message=frame.text)

        result = await self._runtime.run_turn(self._session.session_id, turn, thread)
        await self._report(frame.client_ref, result, thread)

    async def _on_edit(self, frame: ClientEdit) -> None:
        thread = self._thread_for(frame.client_ref)
        turn = self._turn(
            frame.client_ref,
            edit=DirectEdit(anchor=Anchor.parse(frame.anchor), text=frame.value, state=frame.state),
        )
        self._say(
            Speaker.MANAGER,
            UtteranceKind.DECISION,
            frame.value or f"marked {frame.anchor} as {frame.state}",
            turn_id=frame.client_ref,
            anchor=Anchor.parse(frame.anchor),
        )

        result = await self._runtime.run_turn(self._session.session_id, turn, thread)
        await self._report(frame.client_ref, result, thread)

    async def _on_confirm(self, frame: ClientConfirm) -> None:
        thread = self._threads.get(frame.proposal_id)
        if thread is None:
            raise ProtocolError(
                "There is nothing waiting on that answer.",
                details={"proposal_id": frame.proposal_id},
            )

        result = await self._runtime.resume_turn(
            self._session.session_id,
            {"approved": frame.approved, "reason": frame.reason},
            thread,
        )
        self._threads.pop(frame.proposal_id, None)
        await self._report(frame.client_ref, result, thread)

    async def _on_defer(self, frame: ClientDefer) -> None:
        state = self._state()
        question = state.question(frame.question_id)
        if question is None:
            raise ProtocolError(
                "That question is not on this session's agenda.",
                details={"question_id": frame.question_id},
            )

        engine = self._session.active.engine
        result = engine.commit(
            engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_deferred(state, frame.question_id, frame.reason),),
                origin=ChangeOrigin.CHAT,
                actor=self._session.active.session.actor,
                reason=f"Set aside: {frame.reason}",
                turn_id=frame.client_ref,
            )
        )
        self._say(
            Speaker.MANAGER,
            UtteranceKind.DECISION,
            f"Set aside — {frame.reason}",
            turn_id=frame.client_ref,
            anchor=question.anchor,
            seq=result.seq,
            change_id=result.change.change_id,
        )

        await self._send(
            ServerChat(text="Set aside. It will be marked on the card.", focus_anchor=None)
        )
        await self._send_coverage()

    async def _on_undo(self, frame: ClientUndo) -> None:
        before = self._state()
        result = self._session.active.engine.undo(
            frame.change_id, actor=self._session.active.session.actor
        )

        await self._send_blocks(_moved(before, result.state), result.seq)
        await self._send(ServerChat(text="Put that back as it was."))
        await self._send_coverage()

    # --- what goes back ------------------------------------------------------------

    async def _report(self, client_ref: str, result: TurnState, thread: str) -> None:
        # LangGraph adds this key when a node interrupted; it is not part of our state.
        pending = result.get("__interrupt__")
        if pending:
            await self._send_proposal(client_ref, pending, thread)
            return

        seq = result.get("committed_seq")
        if seq is not None:
            proposal = result.get("proposal")
            anchors = tuple(proposal.change.anchors) if proposal else ()
            await self._send_blocks(anchors, seq)

        chat = result.get("chat")
        if chat:
            self._say(
                Speaker.AGENT,
                UtteranceKind.LOOKUP_ANSWER if result.get("lookup") else UtteranceKind.ANSWER,
                chat,
                turn_id=client_ref,
                anchor=_parsed(result.get("focus_anchor")),
                seq=seq,
            )
            await self._send(ServerChat(text=chat, focus_anchor=result.get("focus_anchor")))

        await self._send_coverage()
        await self._send_next_question(client_ref, result)

    async def _send_next_question(self, client_ref: str, result: TurnState) -> None:
        """Record the question the policy chose, so the transcript reads as a conversation."""
        question_id = result.get("next_question_id")
        if not question_id:
            return

        question = self._state().question(question_id)
        if question is not None:
            self._say(
                Speaker.AGENT,
                UtteranceKind.QUESTION,
                question.prompt_seed,
                turn_id=client_ref,
                anchor=question.anchor,
            )

    async def _send_proposal(self, client_ref: str, pending: object, thread: str) -> None:
        payload = _interrupt_value(pending)
        self._say(
            Speaker.AGENT,
            UtteranceKind.PROPOSAL,
            str(payload.get("summary", "")),
            turn_id=client_ref,
        )
        proposal_id = str(payload.get("proposal_id", uuid.uuid4()))
        self._threads[proposal_id] = thread

        await self._send(
            ServerProposal(
                client_ref=client_ref,
                proposal_id=proposal_id,
                summary=str(payload.get("summary", "")),
                problems=tuple(payload.get("problems") or ()),
                evidence={"message": payload.get("evidence_summary")}
                if payload.get("evidence_summary")
                else {},
            )
        )

    async def _send_blocks(self, anchors: tuple[Anchor, ...], seq: int) -> None:
        document = render(self._state())
        by_anchor = {block.anchor: block for block in document.note_blocks()}

        for anchor in anchors:
            block = by_anchor.get(str(anchor))
            await self._send(
                ServerBlockUpdate(
                    seq=seq,
                    anchor=str(anchor),
                    block=_block_payload(block),
                    settled=True,
                )
            )

    async def _send_coverage(self) -> None:
        state = self._state()
        progress = coverage(state)
        question = next_question(state)

        await self._send(
            ServerCoverage(
                seq=self._seq(),
                blocking=CoverageCountsResponse(
                    total=progress.blocking.total,
                    answered=progress.blocking.answered,
                    deferred=progress.blocking.deferred,
                    open=progress.blocking.open,
                    percent_complete=progress.blocking.percent_complete,
                ),
                non_blocking=CoverageCountsResponse(
                    total=progress.non_blocking.total,
                    answered=progress.non_blocking.answered,
                    deferred=progress.non_blocking.deferred,
                    open=progress.non_blocking.open,
                    percent_complete=progress.non_blocking.percent_complete,
                ),
                can_finish=progress.can_finish,
                next_question=QuestionResponse(
                    question_id=question.question_id,
                    anchor=str(question.anchor),
                    kind=str(question.kind),
                    prompt_seed=question.prompt_seed,
                    priority=question.priority,
                    blocking=question.blocking,
                )
                if question
                else None,
            )
        )

    async def _send_error(self, error: InterviewAgentError, *, client_ref: str | None) -> None:
        await self._send(
            ServerError(
                code=error.code,
                message=error.message,
                details=error.details,
                client_ref=client_ref,
            )
        )

    async def _send(self, message: BaseModel) -> None:
        await self._socket.send_json(message.model_dump(mode="json"))

    # --- helpers -------------------------------------------------------------------

    def _turn(self, client_ref: str, **fields: object) -> TurnState:
        turn: TurnState = {
            "session_id": self._session.session_id,
            "turn_id": client_ref,
            "actor": self._session.active.session.actor,
            "message": "",
        }
        turn.update(fields)  # type: ignore[typeddict-item]  # keys are the caller's own
        return turn

    def _say(
        self,
        speaker: Speaker,
        kind: UtteranceKind,
        text: str,
        *,
        turn_id: str,
        anchor: Anchor | None = None,
        seq: int | None = None,
        change_id: str | None = None,
    ) -> None:
        """Record one contribution, so the conversation survives with its decisions."""
        self._session.active.working_copy.say(
            Utterance(
                utterance_id=str(uuid.uuid4()),
                turn_id=turn_id,
                speaker=speaker,
                kind=kind,
                text=text,
                at=self._runtime.clock.now(),
                anchor=anchor,
                seq=seq,
                change_id=change_id,
            )
        )

    def _thread_for(self, client_ref: str) -> str:
        return f"{self._session.session_id}:{client_ref}"

    def _state(self) -> SessionState:
        return self._session.active.working_copy.state

    def _seq(self) -> int:
        return self._session.active.working_copy.log.last_seq


# --- module helpers ---------------------------------------------------------------


def _block_payload(block: NoteBlock | None) -> dict[str, Any]:
    return block.model_dump(mode="json") if block is not None else {"removed": True}


def _moved(before: SessionState, after: SessionState) -> tuple[Anchor, ...]:
    """Anchors whose note is not identical in both states."""
    first = {note.anchor: note for note in before.notes}
    second = {note.anchor: note for note in after.notes}

    return tuple(
        sorted(
            (
                anchor
                for anchor in first.keys() | second.keys()
                if first.get(anchor) != second.get(anchor)
            ),
            key=lambda anchor: anchor.sort_key,
        )
    )


def _interrupt_value(pending: object) -> dict[str, Any]:
    """Read the payload out of whatever shape LangGraph handed back."""
    candidate = pending[0] if isinstance(pending, list | tuple) and pending else pending
    value = getattr(candidate, "value", candidate)
    return value if isinstance(value, dict) else {}


def _parsed(raw: object) -> Anchor | None:
    try:
        return Anchor.parse(raw) if isinstance(raw, str) else None
    except InvalidAnchorError:  # pragma: no cover — focus anchors come from our own state
        return None


def _client_ref_of(raw: object) -> str | None:
    if isinstance(raw, dict):
        ref = raw.get("client_ref")
        return str(ref) if isinstance(ref, str) else None
    return None


@contextmanager
def _turn_context(session_id: str) -> Iterator[None]:
    """Bind the session and turn ids onto every log line this turn produces."""
    bind_correlation(session_id=session_id, turn_id=str(uuid.uuid4()))
    try:
        yield
    finally:
        clear_correlation()


# --- the route ---------------------------------------------------------------------


@router.websocket("/ws/sessions/{session_id}")
async def session_socket(socket: WebSocket, session_id: str) -> None:
    """The turn channel for one session."""
    runtime: Runtime = socket.app.state.runtime
    connections: ConnectionRegister = socket.app.state.connections

    await socket.accept()

    try:
        session = runtime.get(session_id)
        connections.claim(session_id)
    except InterviewAgentError as exc:
        await socket.send_json(exc.to_envelope())
        await socket.close(code=REJECT_CODE, reason=exc.code)
        return

    log.info("socket.opened", session_id=session_id)

    settings = socket.app.state.settings
    channel = SessionChannel(
        socket,
        runtime,
        session,
        max_message_bytes=settings.ws_max_message_bytes,
        rate_limit_per_minute=settings.ws_rate_limit_per_minute,
        heartbeat_s=settings.ws_heartbeat_interval_s,
        missed_heartbeats=settings.ws_missed_heartbeats,
        turn_timeout_s=settings.ws_turn_timeout_s,
        clock=runtime.clock,
    )
    socket.app.state.channels[session_id] = channel
    session.active.autosave.listen(channel.announce_saved)

    try:
        await channel.run()
    except WebSocketDisconnect:  # pragma: no cover — the client vanished mid-send
        log.info("socket.dropped", session_id=session_id)
    finally:
        session.active.autosave.stop_listening(channel.announce_saved)
        socket.app.state.channels.pop(session_id, None)
        connections.release(session_id)
        await session.active.autosave.stop()
        log.info("socket.closed", session_id=session_id)

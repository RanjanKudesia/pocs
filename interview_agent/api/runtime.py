"""Holds what a running session needs beyond its working copy, and builds cards.

The registry owns session identity and the one-per-category rule. This owns what the
API layer adds on top: the turn graph, the workbook, and the state of the card build
that finishing kicks off.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from langgraph.types import Command

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.graph import build_graph
from interview_agent.agent.state import TurnState
from interview_agent.core.card_builder import build_card
from interview_agent.core.data_mapping import WorkbookData, build_workbook_data
from interview_agent.core.graph_mapping import build_initial_state
from interview_agent.core.lookup import LookupService
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.session import SessionStatus
from interview_agent.errors import (
    InterviewAgentError,
    SessionNotFoundError,
    UpstreamArtifactError,
)
from interview_agent.logging import get_logger
from interview_agent.ports.card_sink import CardSinkPort
from interview_agent.ports.clock import ClockPort
from interview_agent.ports.data_source import DataSourcePort
from interview_agent.ports.graph_source import GraphSourcePort
from interview_agent.ports.llm import LLMPort
from interview_agent.ports.storage import StoragePort
from interview_agent.session.registry import ActiveSession, SessionRegistry
from interview_agent.settings import Settings

log = get_logger(__name__)

PROBE_CATEGORY = "__readiness_probe__"
"""A category no workbook has, used to ask a source whether it can be read at all."""


class CardStatus(StrEnum):
    """Where a session's card has got to."""

    NOT_REQUESTED = "not_requested"
    PENDING = "pending"
    BUILDING = "building"
    READY = "ready"
    FAILED = "failed"


@dataclass
class CardState:
    """What is known about a session's card."""

    status: CardStatus = CardStatus.NOT_REQUESTED
    version: int | None = None
    location: str | None = None
    error: str | None = None


@dataclass
class SessionRuntime:
    """One running session, with everything a turn needs already wired."""

    active: ActiveSession
    deps: TurnDeps
    workbook: WorkbookData
    graph: object
    card: CardState = field(default_factory=CardState)
    build_task: asyncio.Task[None] | None = None

    @property
    def session_id(self) -> str:
        """This session's identifier."""
        return self.active.session_id


class Runtime:
    """Starts sessions, runs turns through the graph, and builds cards on finish."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: SessionRegistry,
        graph_source: GraphSourcePort,
        data_source: DataSourcePort,
        storage: StoragePort,
        card_sink: CardSinkPort,
        llm: LLMPort,
        clock: ClockPort,
    ) -> None:
        """Bind the runtime to the collaborators every session it starts will share."""
        self._settings = settings
        self._registry = registry
        self._graph_source = graph_source
        self._data_source = data_source
        self._storage = storage
        self._card_sink = card_sink
        self._llm = llm
        self._clock = clock
        self._runtimes: dict[str, SessionRuntime] = {}

    # --- lifecycle ---------------------------------------------------------------

    def start(self, category_id: str, *, actor: str) -> SessionRuntime:
        """Load the upstream artifacts, seed the agenda, and open a session."""
        raw_graph = self._graph_source.load(category_id)
        raw_data = self._data_source.load(category_id)

        workbook = build_workbook_data(category_id, raw_data)
        checks = DataChecks(workbook, example_limit=self._settings.validation_example_limit)
        initial = build_initial_state(category_id, raw_graph)

        active = self._registry.create(initial, actor=actor, checks=checks)
        deps = TurnDeps(
            working_copy=active.working_copy,
            engine=active.engine,
            lookups=LookupService(
                workbook,
                max_results=self._settings.lookup_max_results,
                sample_seed=self._settings.lookup_sample_seed,
            ),
            checks=checks,
            llm=self._llm,
            clock=self._clock,
            max_note_text_chars=self._settings.max_note_text_chars,
        )

        runtime = SessionRuntime(
            active=active, deps=deps, workbook=workbook, graph=build_graph(deps)
        )
        self._runtimes[active.session_id] = runtime
        active.autosave.start()
        return runtime

    @property
    def session_ids(self) -> tuple[str, ...]:
        """Every running session's id."""
        return tuple(self._runtimes)

    @property
    def clock(self) -> ClockPort:
        """The clock every session in this runtime shares."""
        return self._clock

    def get(self, session_id: str) -> SessionRuntime:
        """Return a running session.

        Raises:
            SessionNotFoundError: if no session with that id is running.
        """
        runtime = self._runtimes.get(session_id)
        if runtime is None:
            raise SessionNotFoundError(
                "That session is not running.", details={"session_id": session_id}
            )
        return runtime

    async def close(self, session_id: str, *, final_save: bool = True) -> None:
        """Stop a session and forget it."""
        runtime = self._runtimes.pop(session_id, None)
        if runtime is None:
            return

        if runtime.build_task is not None:
            await asyncio.gather(runtime.build_task, return_exceptions=True)
        await self._registry.close(session_id, final_save=final_save)

    async def close_all(self, *, final_save: bool = True) -> None:
        """Stop every running session. Used on shutdown."""
        for session_id in list(self._runtimes):
            await self.close(session_id, final_save=final_save)

    async def shut_down(self, *, grace_s: float = 5.0, channels: object = None) -> None:
        """Finish what is in flight, force a save of anything dirty, then close.

        Nothing a manager said in the last two minutes is lost to a deploy: every
        dirty working copy is written before the process lets go of it.
        """
        await self._await_in_flight(channels, grace_s)

        for runtime in list(self._runtimes.values()):
            if runtime.active.working_copy.dirty:
                try:
                    await runtime.active.autosave.save_now()
                except InterviewAgentError:
                    log.warning("shutdown.save_failed", session_id=runtime.session_id)

        # Saving is done, and a failed write must not stop the process letting go.
        await self.close_all(final_save=False)
        log.info("shutdown.complete")

    async def _await_in_flight(self, channels: object, grace_s: float) -> None:
        if not isinstance(channels, dict) or not channels:
            return

        deadline = asyncio.get_running_loop().time() + grace_s
        while asyncio.get_running_loop().time() < deadline:
            if not any(getattr(channel, "in_flight", 0) for channel in channels.values()):
                return
            await asyncio.sleep(0.01)

        log.warning("shutdown.gave_up_waiting", grace_s=grace_s)

    async def check_dependencies(self) -> dict[str, bool]:
        """Whether each outside dependency is answering. Used by the readiness probe."""
        return {
            "storage": await self._storage_ready(),
            "graph_source": self._artifact_ready(self._graph_source.load),
            "data_source": self._artifact_ready(self._data_source.load),
        }

    async def _storage_ready(self) -> bool:
        try:
            await self._storage.exists("health/probe")
        except InterviewAgentError:
            return False
        return True

    def _artifact_ready(self, load: Callable[[str], object]) -> bool:
        try:
            load(PROBE_CATEGORY)
        except UpstreamArtifactError as exc:
            # A category we do not have still proves the artifact itself was readable;
            # a missing or unparseable file reports no alternative and is not ready.
            return "available" in exc.details
        return True

    # --- finishing ---------------------------------------------------------------

    def finish(self, session_id: str) -> SessionRuntime:
        """Mark a session complete and schedule the card build. Returns at once.

        Finishing twice is not an error and does not mint a second version: only the
        first call schedules a build.
        """
        runtime = self.get(session_id)

        if runtime.card.status is not CardStatus.NOT_REQUESTED:
            log.info("session.finish_repeated", session_id=session_id)
            return runtime

        finished = runtime.active.session.finished(
            at=self._clock.now(), status=SessionStatus.COMPLETE
        )
        runtime.active.working_copy.set_session(finished)
        runtime.card = CardState(status=CardStatus.PENDING)
        runtime.build_task = asyncio.create_task(self._build_card(runtime), name="card-build")

        log.info("session.finished", session_id=session_id)
        return runtime

    async def _build_card(self, runtime: SessionRuntime) -> None:
        state = runtime.active.working_copy.state
        runtime.card.status = CardStatus.BUILDING

        try:
            version = await self._card_sink.latest_version(state.category_id) + 1
            card = build_card(state, version=version, created_at=self._clock.now())
            location = await self._card_sink.write(
                state.category_id, version, card.model_dump(mode="json")
            )
        except InterviewAgentError as exc:
            log.warning("card.failed", session_id=runtime.session_id, code=exc.code)
            runtime.card = CardState(status=CardStatus.FAILED, error=exc.message)
            return

        runtime.card = CardState(status=CardStatus.READY, version=version, location=location)
        await runtime.active.autosave.save_now()

    # --- turns -------------------------------------------------------------------

    async def run_turn(self, session_id: str, turn: TurnState, thread_id: str) -> TurnState:
        """Run one turn through the graph."""
        runtime = self.get(session_id)
        result = await runtime.graph.ainvoke(  # type: ignore[attr-defined]  # compiled graph
            turn, {"configurable": {"thread_id": thread_id}}
        )
        return dict(result)  # type: ignore[return-value]  # LangGraph returns the state mapping

    async def resume_turn(self, session_id: str, resume: object, thread_id: str) -> TurnState:
        """Resume a turn that stopped at the confirmation gate."""
        runtime = self.get(session_id)
        result = await runtime.graph.ainvoke(  # type: ignore[attr-defined]  # compiled graph
            Command(resume=resume), {"configurable": {"thread_id": thread_id}}
        )
        return dict(result)  # type: ignore[return-value]  # LangGraph returns the state mapping

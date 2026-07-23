"""The in-memory register of running sessions. One per category, never resumed."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from interview_agent.core.commit import CommitEngine
from interview_agent.core.coverage_policy import seed_questions
from interview_agent.core.validation.blast_radius import (
    DEFAULT_MAX_NOTES_REMOVED,
    DEFAULT_MAX_PROPORTION,
)
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.session import Session, SessionState, SessionStatus
from interview_agent.errors import SessionAlreadyActiveError, SessionNotFoundError
from interview_agent.logging import get_logger
from interview_agent.ports.clock import ClockPort
from interview_agent.ports.storage import StoragePort
from interview_agent.session.autosave import AutosaveTask
from interview_agent.session.working_copy import WorkingCopy

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ActiveSession:
    """Everything held in memory for one running interview."""

    working_copy: WorkingCopy
    engine: CommitEngine
    autosave: AutosaveTask

    @property
    def session(self) -> Session:
        """The session record."""
        return self.working_copy.session

    @property
    def session_id(self) -> str:
        """This session's identifier."""
        return self.working_copy.session.session_id


class SessionRegistry:
    """Holds the running sessions and enforces one at a time per category.

    Sessions are started deliberately and never resumed: starting a second for a
    category that already has one open is an error, not a silent takeover.
    """

    def __init__(
        self,
        storage: StoragePort,
        clock: ClockPort,
        *,
        autosave_interval_s: float,
        max_notes_removed: int = DEFAULT_MAX_NOTES_REMOVED,
        max_proportion_removed: float = DEFAULT_MAX_PROPORTION,
    ) -> None:
        """Bind the registry to the dependencies every session it creates will share."""
        self._storage = storage
        self._clock = clock
        self._autosave_interval_s = autosave_interval_s
        self._max_notes_removed = max_notes_removed
        self._max_proportion_removed = max_proportion_removed
        self._by_id: dict[str, ActiveSession] = {}
        self._by_category: dict[str, str] = {}

    def __len__(self) -> int:
        """How many sessions are currently running."""
        return len(self._by_id)

    @property
    def session_ids(self) -> tuple[str, ...]:
        """Every running session's id, in the order they were started."""
        return tuple(self._by_id)

    def create(
        self,
        initial_state: SessionState,
        *,
        actor: str,
        checks: DataChecks | None = None,
    ) -> ActiveSession:
        """Start a session for the category ``initial_state`` describes.

        The agenda is seeded here, from the notes and from what the workbook says, so
        a session begins knowing what it needs to ask.

        Raises:
            SessionAlreadyActiveError: if that category already has one open.
        """
        category_id = initial_state.category_id

        if category_id in self._by_category:
            raise SessionAlreadyActiveError(
                f"'{category_id}' already has a session open.",
                details={
                    "category_id": category_id,
                    "session_id": self._by_category[category_id],
                },
            )

        session = Session(
            session_id=str(uuid.uuid4()),
            category_id=category_id,
            actor=actor,
            status=SessionStatus.ACTIVE,
            started_at=self._clock.now(),
        )
        seeded = initial_state.model_copy(
            update={"questions": seed_questions(initial_state, checks)}
        )
        working_copy = WorkingCopy(session, seeded)
        active = self._build(working_copy)

        self._by_id[session.session_id] = active
        self._by_category[category_id] = session.session_id

        log.info(
            "session.created",
            session_id=session.session_id,
            category_id=category_id,
            notes=len(seeded.notes),
            questions=len(seeded.questions),
        )
        return active

    def adopt(self, working_copy: WorkingCopy) -> ActiveSession:
        """Take a working copy read back from storage and put it back on the air.

        The one-per-category rule still holds: a category with a session already open
        cannot have a second, even a resumed one.
        """
        category_id = working_copy.session.category_id

        if category_id in self._by_category:
            raise SessionAlreadyActiveError(
                f"'{category_id}' already has a session open.",
                details={
                    "category_id": category_id,
                    "session_id": self._by_category[category_id],
                },
            )

        active = self._build(working_copy)
        self._by_id[working_copy.session.session_id] = active
        self._by_category[category_id] = working_copy.session.session_id

        log.info(
            "session.resumed",
            session_id=working_copy.session.session_id,
            category_id=category_id,
            changes=len(working_copy.log),
            said=len(working_copy.transcript),
        )
        return active

    def _build(self, working_copy: WorkingCopy) -> ActiveSession:
        return ActiveSession(
            working_copy=working_copy,
            engine=CommitEngine(
                working_copy,
                self._clock,
                max_notes_removed=self._max_notes_removed,
                max_proportion_removed=self._max_proportion_removed,
            ),
            autosave=AutosaveTask(
                working_copy,
                self._storage,
                self._clock,
                interval_s=self._autosave_interval_s,
            ),
        )

    def get(self, session_id: str) -> ActiveSession:
        """Return a running session.

        Raises:
            SessionNotFoundError: if no session with that id is running.
        """
        active = self._by_id.get(session_id)
        if active is None:
            raise SessionNotFoundError(
                "That session is not running.",
                details={"session_id": session_id},
            )
        return active

    def get_by_category(self, category_id: str) -> ActiveSession | None:
        """Return the session open for a category, or None."""
        session_id = self._by_category.get(category_id)
        return self._by_id.get(session_id) if session_id else None

    async def close(self, session_id: str, *, final_save: bool = True) -> None:
        """Stop a session's autosave and forget it, freeing the category.

        Raises:
            SessionNotFoundError: if no session with that id is running.
        """
        active = self.get(session_id)

        await active.autosave.stop(final_save=final_save)

        self._by_id.pop(session_id, None)
        self._by_category.pop(active.session.category_id, None)

        log.info(
            "session.closed",
            session_id=session_id,
            category_id=active.session.category_id,
            changes=len(active.working_copy.log),
        )

    async def close_all(self) -> None:
        """Stop every running session. Used on shutdown."""
        for session_id in self.session_ids:
            await self.close(session_id)

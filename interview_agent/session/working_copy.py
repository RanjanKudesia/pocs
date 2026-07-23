"""The held state of one running session: what it started as, and everything since."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from interview_agent.domain.changes import Change, ChangeLog
from interview_agent.domain.session import Session, SessionState
from interview_agent.domain.transcript import Transcript, Utterance
from interview_agent.errors import StorageError
from interview_agent.ports.storage import StoredDocument

DOCUMENT_VERSION = 1


class WorkingCopyDocument(BaseModel, frozen=True):
    """The persisted form of a working copy.

    Deliberately stores the starting state and the change log rather than the
    current state: the log is the truth, and loading folds it back. A document that
    disagreed with its own history would be caught the moment it was read.
    """

    document_version: int = DOCUMENT_VERSION
    session: Session
    initial_state: SessionState
    changes: tuple[Change, ...] = ()
    utterances: tuple[Utterance, ...] = ()
    saved_at: datetime | None = None


class WorkingCopy:
    """One session's state, its change log, and whether it needs saving.

    Only :class:`~interview_agent.core.commit.CommitEngine` calls :meth:`record`.
    Everything else reads.
    """

    def __init__(
        self,
        session: Session,
        initial_state: SessionState,
        *,
        log: ChangeLog | None = None,
        transcript: Transcript | None = None,
        last_saved_at: datetime | None = None,
    ) -> None:
        """Hold ``initial_state`` as the session's starting point."""
        self._session = session
        self._initial_state = initial_state
        self._log = log or ChangeLog()
        self._transcript = transcript or Transcript()
        self._state = self._log.fold(initial_state)
        self._dirty = False
        self._last_saved_at = last_saved_at

    # --- reading ----------------------------------------------------------------

    @property
    def session(self) -> Session:
        """The session this copy belongs to."""
        return self._session

    @property
    def state(self) -> SessionState:
        """The current understanding."""
        return self._state

    @property
    def initial_state(self) -> SessionState:
        """What the session started from, before any change."""
        return self._initial_state

    @property
    def log(self) -> ChangeLog:
        """The append-only history behind :attr:`state`."""
        return self._log

    @property
    def transcript(self) -> Transcript:
        """Everything said in this session, oldest first."""
        return self._transcript

    @property
    def dirty(self) -> bool:
        """Whether there are committed changes not yet persisted."""
        return self._dirty

    @property
    def last_saved_at(self) -> datetime | None:
        """When this copy was last written to storage, if ever."""
        return self._last_saved_at

    # --- writing ----------------------------------------------------------------

    def record(self, change: Change, state: SessionState) -> None:
        """Append a numbered change and adopt the state it produced.

        The commit engine has already assigned the sequence number and applied the
        change; this stores both together so they can never drift apart.
        """
        self._log.append(change)
        self._state = state
        self._dirty = True

    def say(self, utterance: Utterance) -> None:
        """Record something said.

        Not a state change, so it does not go through the commit engine — but it does
        make the copy dirty, because losing the conversation to a crash would leave
        the decisions unexplained.
        """
        self._transcript.append(utterance)
        self._dirty = True

    def set_session(self, session: Session) -> None:
        """Replace the session record, e.g. on finishing. Marks the copy dirty."""
        self._session = session
        self._dirty = True

    def mark_saved(self, *, at: datetime, up_to_seq: int) -> None:
        """Record a successful save of everything up to ``up_to_seq``.

        Stays dirty if a commit landed while the write was in flight — otherwise a
        slow save would quietly swallow the change that arrived during it.
        """
        self._last_saved_at = at
        if self._log.last_seq == up_to_seq:
            self._dirty = False

    # --- persistence ------------------------------------------------------------

    def to_document(self) -> StoredDocument:
        """Serialise for storage."""
        document = WorkingCopyDocument(
            session=self._session,
            initial_state=self._initial_state,
            changes=self._log.entries,
            utterances=self._transcript.entries,
            saved_at=self._last_saved_at,
        )
        dumped: dict[str, Any] = document.model_dump(mode="json")
        return dumped

    @classmethod
    def from_document(cls, document: StoredDocument) -> WorkingCopy:
        """Rebuild a working copy from storage, folding the log back into state.

        Raises:
            StorageError: if the document is not a working copy this version reads.
        """
        try:
            parsed = WorkingCopyDocument.model_validate(dict(document))
        except ValueError as exc:
            raise StorageError("That document is not a session working copy.") from exc

        if parsed.document_version != DOCUMENT_VERSION:
            raise StorageError(
                "That working copy was written by a different version of this service.",
                details={"found": parsed.document_version, "expected": DOCUMENT_VERSION},
            )

        return cls(
            parsed.session,
            parsed.initial_state,
            log=ChangeLog(parsed.changes),
            transcript=Transcript(parsed.utterances),
            last_saved_at=parsed.saved_at,
        )

    def storage_key(self) -> str:
        """Where this copy belongs in storage."""
        return f"sessions/{self._session.session_id}"

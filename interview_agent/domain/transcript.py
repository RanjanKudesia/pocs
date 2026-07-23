"""The conversation itself: what was said, by whom, and what it changed.

Kept beside the change log rather than inside it. A change records a decision; an
utterance records the exchange that produced one — or produced nothing, which is just
as much of the session. The two join on ``turn_id``, and an utterance that caused a
commit also carries its sequence number, so any line of the notes can be traced back
to the sentence that settled it.

Append-only, for the same reason the change log is: the record of a conversation that
can be edited afterwards is not a record.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor


class Speaker(StrEnum):
    """Who said it."""

    MANAGER = "manager"
    AGENT = "agent"
    SYSTEM = "system"


class UtteranceKind(StrEnum):
    """What sort of contribution it was."""

    MESSAGE = "message"
    QUESTION = "question"
    ANSWER = "answer"
    CLARIFICATION = "clarification"
    LOOKUP_ANSWER = "lookup_answer"
    PROPOSAL = "proposal"
    DECISION = "decision"
    NOTICE = "notice"


class Utterance(BaseModel, frozen=True):
    """One thing said, in the order it was said."""

    utterance_id: str
    turn_id: str = Field(description="Ties everything said in one exchange together.")
    speaker: Speaker
    kind: UtteranceKind
    text: str
    at: datetime
    anchor: Anchor | None = Field(
        default=None, description="The line it was about, when it was about one."
    )
    seq: int | None = Field(
        default=None, description="The commit it produced, when it produced one."
    )
    change_id: str | None = None


class Transcript:
    """Everything said in one session, oldest first.

    Nothing is ever removed or rewritten. An undo appends a decision saying so.
    """

    def __init__(self, entries: tuple[Utterance, ...] = ()) -> None:
        """Start a transcript, optionally from one already recorded."""
        self._entries: list[Utterance] = list(entries)

    def __len__(self) -> int:
        """How many things have been said."""
        return len(self._entries)

    @property
    def entries(self) -> tuple[Utterance, ...]:
        """Everything said, oldest first."""
        return tuple(self._entries)

    def append(self, utterance: Utterance) -> None:
        """Add one contribution to the end."""
        self._entries.append(utterance)

    def turn(self, turn_id: str) -> tuple[Utterance, ...]:
        """Everything said in one exchange."""
        return tuple(entry for entry in self._entries if entry.turn_id == turn_id)

    def for_anchor(self, anchor: Anchor) -> tuple[Utterance, ...]:
        """Everything said about one line, so a meaning can be traced to its sentence."""
        return tuple(entry for entry in self._entries if entry.anchor == anchor)

    def since(self, seq: int) -> tuple[Utterance, ...]:
        """Everything said after a given commit."""
        return tuple(entry for entry in self._entries if entry.seq is not None and entry.seq > seq)

    def last(self, count: int) -> tuple[Utterance, ...]:
        """The most recent ``count`` contributions, oldest first."""
        return tuple(self._entries[-count:]) if count > 0 else ()

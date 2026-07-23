"""The change log: state is the fold of an ordered, append-only sequence of changes."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note
from interview_agent.domain.questions import Question
from interview_agent.domain.session import SessionState


class ChangeOrigin(StrEnum):
    """Who or what asked for a change. Recorded on every entry, logged on commit."""

    CHAT = "chat"
    DIRECT_EDIT = "direct_edit"
    SYSTEM = "system"


class NoteDelta(BaseModel, frozen=True):
    """What one anchor looked like before and after.

    ``before is None`` adds a note; ``after is None`` removes one. Both None is
    meaningless and rejected by the commit engine.
    """

    anchor: Anchor
    before: Note | None = None
    after: Note | None = None

    def inverse(self) -> NoteDelta:
        """The delta that undoes this one."""
        return NoteDelta(anchor=self.anchor, before=self.after, after=self.before)

    def is_noop(self) -> bool:
        """Whether this delta would leave the anchor exactly as it found it."""
        return self.before == self.after


class QuestionDelta(BaseModel, frozen=True):
    """What one question looked like before and after.

    Carries the anchor it hangs off so the same scoping rule covers the agenda: a
    change may only touch the questions belonging to lines it named.
    """

    question_id: str
    anchor: Anchor
    before: Question | None = None
    after: Question | None = None

    def inverse(self) -> QuestionDelta:
        """The delta that undoes this one."""
        return QuestionDelta(
            question_id=self.question_id,
            anchor=self.anchor,
            before=self.after,
            after=self.before,
        )

    def is_noop(self) -> bool:
        """Whether this delta would leave the question exactly as it found it."""
        return self.before == self.after


class Change(BaseModel, frozen=True):
    """One unit of intent, scoped to the anchors it names.

    ``anchors`` is the declared scope: the commit engine refuses anything whose
    deltas reach beyond it. ``seq`` is None until the engine assigns one; a change
    only enters the log once it has one.
    """

    change_id: str
    origin: ChangeOrigin
    actor: str
    created_at: datetime
    anchors: tuple[Anchor, ...] = Field(description="The scope this change declares.")
    deltas: tuple[NoteDelta, ...] = ()
    question_deltas: tuple[QuestionDelta, ...] = ()
    reason: str = ""
    turn_id: str | None = Field(
        default=None,
        description="The exchange this came out of, joining it to the transcript.",
    )
    seq: int | None = Field(default=None, ge=1, description="Assigned at commit, never reused.")
    inverse_of: str | None = Field(
        default=None,
        description="Set when this entry exists to undo an earlier one.",
    )
    override_reason: str | None = Field(
        default=None,
        description="Why the manager committed this despite contradicting evidence.",
    )
    overridden_evidence: Evidence | None = Field(
        default=None,
        description="The evidence that was overridden, kept alongside the claim.",
    )
    confirmed_by_manager: bool = Field(
        default=False,
        description="Set when a manager has explicitly approved a large or contested change.",
    )

    def touched_anchors(self) -> frozenset[Anchor]:
        """Every anchor this change's deltas actually reach, notes and agenda alike."""
        return frozenset(delta.anchor for delta in self.deltas) | frozenset(
            delta.anchor for delta in self.question_deltas
        )

    def is_empty(self) -> bool:
        """Whether this change would alter nothing at all."""
        return not self.deltas and not self.question_deltas

    def alters_nothing(self) -> bool:
        """Whether every delta it carries would leave things exactly as they are."""
        return all(delta.is_noop() for delta in self.deltas) and all(
            delta.is_noop() for delta in self.question_deltas
        )

    def undeclared_anchors(self) -> frozenset[Anchor]:
        """Anchors the deltas touch that the change did not name."""
        return self.touched_anchors() - frozenset(self.anchors)

    def inverse(self, *, change_id: str, actor: str, created_at: datetime) -> Change:
        """Build the change that undoes this one. Nothing is ever removed from a log."""
        return Change(
            change_id=change_id,
            origin=ChangeOrigin.SYSTEM,
            actor=actor,
            created_at=created_at,
            anchors=self.anchors,
            deltas=tuple(delta.inverse() for delta in self.deltas),
            question_deltas=tuple(delta.inverse() for delta in self.question_deltas),
            reason=f"Undo of {self.change_id}.",
            inverse_of=self.change_id,
            confirmed_by_manager=True,
        )


def apply_change(state: SessionState, change: Change) -> SessionState:
    """Return ``state`` with ``change`` applied. Pure: nothing is mutated.

    Order is preserved — an existing note is replaced where it sits, a new one is
    appended, and a removal closes the gap. This is the only function that turns a
    change into state, so folding a log and applying as you go cannot diverge.

    A removal that is later undone puts the line back at the end of the list rather
    than where it sat, since nothing records its position. The renderer groups by
    sheet and table, so the document the manager reads is unaffected.
    """
    return state.model_copy(
        update={
            "notes": _apply_notes(state.notes, change.deltas),
            "questions": _apply_questions(state.questions, change.question_deltas),
        }
    )


def _apply_notes(notes: tuple[Note, ...], deltas: tuple[NoteDelta, ...]) -> tuple[Note, ...]:
    working = list(notes)
    position = {note.anchor: index for index, note in enumerate(working)}

    for delta in deltas:
        index = position.get(delta.anchor)

        if delta.after is None:
            if index is not None:
                working.pop(index)
                position = {note.anchor: i for i, note in enumerate(working)}
            continue

        if index is None:
            position[delta.after.anchor] = len(working)
            working.append(delta.after)
        else:
            working[index] = delta.after

    return tuple(working)


def _apply_questions(
    questions: tuple[Question, ...], deltas: tuple[QuestionDelta, ...]
) -> tuple[Question, ...]:
    working = list(questions)
    position = {question.question_id: index for index, question in enumerate(working)}

    for delta in deltas:
        index = position.get(delta.question_id)

        if delta.after is None:
            if index is not None:
                working.pop(index)
                position = {q.question_id: i for i, q in enumerate(working)}
            continue

        if index is None:
            position[delta.after.question_id] = len(working)
            working.append(delta.after)
        else:
            working[index] = delta.after

    return tuple(working)


class ChangeLog:
    """An append-only record of every committed change, in commit order.

    The log is the truth; :class:`SessionState` is a fold of it. Undo appends an
    inverse entry — nothing is ever removed, so the log always explains the state.
    """

    def __init__(self, entries: tuple[Change, ...] = ()) -> None:
        """Start a log, optionally from entries already committed and persisted."""
        self._entries: list[Change] = list(entries)

    def __len__(self) -> int:
        """How many changes have been committed."""
        return len(self._entries)

    @property
    def entries(self) -> tuple[Change, ...]:
        """Every committed change, oldest first."""
        return tuple(self._entries)

    @property
    def last_seq(self) -> int:
        """The highest sequence number assigned so far; 0 for an empty log."""
        return self._entries[-1].seq or 0 if self._entries else 0

    def next_seq(self) -> int:
        """The sequence number the next commit will take."""
        return self.last_seq + 1

    def append(self, change: Change) -> None:
        """Add a committed change to the end of the log.

        Raises:
            ValueError: if the change carries no sequence number, or one that would
                break the strictly increasing order.
        """
        if change.seq is None:
            raise ValueError("A change must be given a sequence number before it is logged.")
        if change.seq != self.next_seq():
            raise ValueError(
                f"Sequence numbers must increase by one: expected {self.next_seq()}, "
                f"got {change.seq}."
            )
        self._entries.append(change)

    def find(self, change_id: str) -> Change | None:
        """Return the entry with that id, or None."""
        for entry in self._entries:
            if entry.change_id == change_id:
                return entry
        return None

    def fold(self, initial_state: SessionState) -> SessionState:
        """Replay the whole log over ``initial_state``.

        Folding from scratch must always equal the state built by applying changes
        one at a time. A property test holds the two together.
        """
        state = initial_state
        for entry in self._entries:
            state = apply_change(state, entry)
        return state

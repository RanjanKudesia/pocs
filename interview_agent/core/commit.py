"""The single writer. Every mutation of session state passes through here.

Nothing else writes. The agent proposes, a manager edits, the system seeds — all of
it arrives as a :class:`Change` and leaves with a sequence number, or is refused.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from interview_agent.core.validation import ValidationResult
from interview_agent.core.validation.blast_radius import (
    DEFAULT_MAX_NOTES_REMOVED,
    DEFAULT_MAX_PROPORTION,
    check_blast_radius,
)
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import (
    Change,
    ChangeOrigin,
    NoteDelta,
    QuestionDelta,
    apply_change,
)
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.questions import Question
from interview_agent.domain.session import SessionState
from interview_agent.errors import CommitError, ConfirmationRequiredError, UnscopedChangeError
from interview_agent.logging import get_logger
from interview_agent.ports.clock import ClockPort
from interview_agent.session.working_copy import WorkingCopy

log = get_logger(__name__)


class ProposalResult(BaseModel, frozen=True):
    """The verdict on a change that has not been applied.

    Validation never blocks a human decision — it reports, and the caller decides.
    """

    change: Change
    accepted: bool
    problems: tuple[str, ...] = Field(
        default=(),
        description="Why this cannot commit as it stands, in business language.",
    )
    blast_radius: ValidationResult | None = Field(
        default=None,
        description="What this would remove, and whether that needs confirming.",
    )

    @property
    def requires_confirmation(self) -> bool:
        """Whether a manager has to say yes before this can commit."""
        return self.blast_radius is not None and self.blast_radius.requires_confirmation


class Override(BaseModel, frozen=True):
    """A manager's decision to commit against what the workbook says.

    The reason and the contradicting evidence travel together, so an entry can
    never record the claim without recording what it overrode.
    """

    reason: str = Field(description="Why the manager is right and the data misleading.")
    evidence: Evidence | None = Field(
        default=None,
        description="What the check found, kept alongside the claim.",
    )


class CommitResult(BaseModel, frozen=True):
    """What a commit produced: the numbered entry and the state that followed it."""

    change: Change
    state: SessionState

    @property
    def seq(self) -> int:
        """The sequence number this commit was given."""
        assert self.change.seq is not None  # noqa: S101 — guaranteed by CommitEngine.commit
        return self.change.seq


class CommitEngine:
    """Assigns sequence numbers, enforces scope, appends to the log, applies to state.

    Holds a :class:`WorkingCopy` and is the only thing permitted to mutate it.
    """

    def __init__(
        self,
        working_copy: WorkingCopy,
        clock: ClockPort,
        *,
        max_notes_removed: int = DEFAULT_MAX_NOTES_REMOVED,
        max_proportion_removed: float = DEFAULT_MAX_PROPORTION,
    ) -> None:
        """Bind the engine to the working copy it alone may write to."""
        self._working_copy = working_copy
        self._clock = clock
        self._max_notes_removed = max_notes_removed
        self._max_proportion_removed = max_proportion_removed

    @property
    def state(self) -> SessionState:
        """The current state. Read-only; changes arrive through :meth:`commit`."""
        return self._working_copy.state

    # --- building changes -------------------------------------------------------

    def draft(
        self,
        *,
        anchors: tuple[Anchor, ...],
        deltas: tuple[NoteDelta, ...] = (),
        question_deltas: tuple[QuestionDelta, ...] = (),
        origin: ChangeOrigin,
        actor: str,
        reason: str = "",
        turn_id: str | None = None,
        confirmed_by_manager: bool = False,
        override: Override | None = None,
    ) -> Change:
        """Build an unnumbered change, timestamped by the injected clock.

        Pass ``override`` when a manager is committing against what the workbook
        says: both the claim and the evidence it contradicts are kept on the entry.
        """
        return Change(
            change_id=str(uuid.uuid4()),
            origin=origin,
            actor=actor,
            created_at=self._clock.now(),
            anchors=anchors,
            deltas=deltas,
            question_deltas=question_deltas,
            reason=reason,
            turn_id=turn_id,
            confirmed_by_manager=confirmed_by_manager,
            override_reason=override.reason if override else None,
            overridden_evidence=override.evidence if override else None,
        )

    # --- the three operations ---------------------------------------------------

    def propose(self, change: Change) -> ProposalResult:
        """Check a change without applying it. Never mutates anything.

        A change that only needs confirming is still ``accepted`` — validation
        reports, it does not refuse. The confirmation gate is enforced at commit.
        """
        problems = self._problems_with(change)
        radius = self._blast_radius(change)

        return ProposalResult(
            change=change,
            accepted=not problems,
            problems=tuple(problems),
            blast_radius=radius,
        )

    def _blast_radius(self, change: Change) -> ValidationResult:
        return check_blast_radius(
            self._working_copy.state,
            change,
            max_notes_removed=self._max_notes_removed,
            max_proportion=self._max_proportion_removed,
        )

    def commit(self, change: Change) -> CommitResult:
        """Assign a sequence number, append to the log, apply to state.

        Raises:
            UnscopedChangeError: if the change would touch an anchor it did not name.
            ConfirmationRequiredError: if it would remove more than the thresholds
                allow and no manager has confirmed it.
            CommitError: if the change is malformed or already numbered.
        """
        self._reject_if_unusable(change)
        self._reject_if_unconfirmed(change)

        numbered = change.model_copy(update={"seq": self._working_copy.log.next_seq()})
        before = self._working_copy.state
        after = apply_change(before, numbered)

        self._reject_if_it_reached_further(numbered, before, after)

        self._working_copy.record(numbered, after)

        log.info(
            "commit.applied",
            session_id=self._working_copy.session.session_id,
            seq=numbered.seq,
            anchors=[str(anchor) for anchor in numbered.anchors],
            origin=str(numbered.origin),
            change_id=numbered.change_id,
            overridden=numbered.override_reason is not None,
        )
        return CommitResult(change=numbered, state=after)

    def undo(self, change_id: str, *, actor: str) -> CommitResult:
        """Append the inverse of an earlier change. Nothing is removed from the log.

        Raises:
            CommitError: if no committed change carries that id.
        """
        original = self._working_copy.log.find(change_id)
        if original is None:
            raise CommitError(
                "That change is not in this session's history.",
                details={"change_id": change_id},
            )

        inverse = original.inverse(
            change_id=str(uuid.uuid4()),
            actor=actor,
            created_at=self._clock.now(),
        )
        return self.commit(inverse)

    # --- the rules --------------------------------------------------------------

    def _problems_with(self, change: Change) -> list[str]:
        problems: list[str] = []

        if change.is_empty():
            problems.append("This change would not alter anything.")
        elif change.alters_nothing():
            problems.append("This change would leave every line exactly as it is.")
        if any(delta.before is None and delta.after is None for delta in change.deltas):
            problems.append("A change must say what a line should become, or that it goes.")

        undeclared = change.undeclared_anchors()
        if undeclared:
            problems.append(
                "This change reaches lines it did not name: "
                + ", ".join(sorted(str(anchor) for anchor in undeclared))
                + "."
            )

        mismatched = [
            str(delta.anchor)
            for delta in change.deltas
            if delta.after is not None and delta.after.anchor != delta.anchor
        ]
        if mismatched:
            problems.append(
                "A line's content must belong to the line it replaces: "
                + ", ".join(sorted(mismatched))
                + "."
            )

        return problems

    def _reject_if_unusable(self, change: Change) -> None:
        if change.seq is not None:
            raise CommitError(
                "That change has already been committed.",
                details={"change_id": change.change_id, "seq": change.seq},
            )

        undeclared = change.undeclared_anchors()
        if undeclared:
            raise UnscopedChangeError(
                "A change may only alter the lines it names.",
                details={
                    "declared": sorted(str(anchor) for anchor in change.anchors),
                    "undeclared": sorted(str(anchor) for anchor in undeclared),
                },
            )

        problems = self._problems_with(change)
        if problems:
            raise CommitError(problems[0], details={"problems": problems})

    def _reject_if_unconfirmed(self, change: Change) -> None:
        if change.confirmed_by_manager:
            return

        radius = self._blast_radius(change)
        if radius.requires_confirmation:
            raise ConfirmationRequiredError(
                radius.message,
                details={"evidence": radius.evidence.model_dump() if radius.evidence else {}},
            )

    def _reject_if_it_reached_further(
        self,
        change: Change,
        before: SessionState,
        after: SessionState,
    ) -> None:
        """Compare the two states directly, rather than trusting the deltas.

        The declared scope is checked before applying; this checks the result. It is
        what stops a change from cascading into neighbouring lines, whoever wrote it.
        """
        declared = frozenset(change.anchors)
        moved = _differing_anchors(before, after) - declared

        if moved:
            raise UnscopedChangeError(
                "Applying that change would alter lines it did not name.",
                details={
                    "declared": sorted(str(anchor) for anchor in declared),
                    "also_changed": sorted(str(anchor) for anchor in moved),
                },
            )


def _differing_anchors(before: SessionState, after: SessionState) -> frozenset[Anchor]:
    """Every anchor whose note or questions are not identical in both states."""
    before_notes = {note.anchor: note for note in before.notes}
    after_notes = {note.anchor: note for note in after.notes}

    moved = {
        anchor
        for anchor in before_notes.keys() | after_notes.keys()
        if before_notes.get(anchor) != after_notes.get(anchor)
    }

    before_questions = _questions_by_anchor(before)
    after_questions = _questions_by_anchor(after)
    moved |= {
        anchor
        for anchor in before_questions.keys() | after_questions.keys()
        if before_questions.get(anchor, ()) != after_questions.get(anchor, ())
    }

    return frozenset(moved)


def _questions_by_anchor(state: SessionState) -> dict[Anchor, tuple[Question, ...]]:
    grouped: dict[Anchor, list[Question]] = {}
    for question in state.questions:
        grouped.setdefault(question.anchor, []).append(question)
    return {anchor: tuple(questions) for anchor, questions in grouped.items()}

"""The agenda: what is still open, what to ask next, and when the session can end.

Which question is asked next is decided here, in code. The model interprets answers
and phrases questions; it never chooses one. Priority is an explicit scoring function
so it can be argued with and tested, rather than a judgement made per turn.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, Field

from interview_agent.core.validation import ValidationResult
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.domain.changes import QuestionDelta
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note, NoteKind, NoteState
from interview_agent.domain.questions import Question, QuestionKind, QuestionState
from interview_agent.domain.session import RelationshipOutline, SessionState
from interview_agent.errors import DomainError

# --- scoring --------------------------------------------------------------------
#
# Rank by how much rests on the answer. A table's meaning is depended on by every
# link that touches it, so it outranks any one of those links. The weights are here,
# in one place, on purpose.

BASE_SCORES: dict[QuestionKind, int] = {
    QuestionKind.MEANING: 100,
    QuestionKind.MEASURE: 90,
    QuestionKind.CONTRADICTION: 80,
    QuestionKind.RELATIONSHIP: 50,
    QuestionKind.EXCLUSION: 40,
    QuestionKind.FREE: 10,
}

DEPENDENCY_WEIGHT = 10
"""Added to the score for each other line that leans on this one."""

FULL_MATCH = 1.0


class CoverageCounts(BaseModel, frozen=True):
    """How far through one class of question the session has got."""

    total: int = 0
    answered: int = 0
    deferred: int = 0

    @property
    def open(self) -> int:
        """How many are still waiting for the manager."""
        return self.total - self.answered - self.deferred

    @property
    def resolved(self) -> int:
        """How many need no further asking, whether answered or set aside."""
        return self.answered + self.deferred

    @property
    def percent_complete(self) -> float:
        """Share resolved, 0-100. An empty agenda counts as complete."""
        if self.total == 0:
            return 100.0
        return round(self.resolved / self.total * 100, 1)

    @property
    def complete(self) -> bool:
        """Whether nothing in this class is still open."""
        return self.open == 0


class Coverage(BaseModel, frozen=True):
    """The session's progress, split by what it must settle and what it need not."""

    blocking: CoverageCounts = Field(default_factory=CoverageCounts)
    non_blocking: CoverageCounts = Field(default_factory=CoverageCounts)

    @property
    def can_finish(self) -> bool:
        """Whether everything that must be settled has been."""
        return self.blocking.complete


# --- seeding --------------------------------------------------------------------


def seed_questions(state: SessionState, checks: DataChecks | None = None) -> tuple[Question, ...]:
    """Build the starting agenda from the notes and from what the workbook says.

    Three sources, in order of precedence per line: a mismatch between the graph and
    the data, a line nobody has described, and a line we have only guessed at. A link
    the data fully confirms produces no question — an hour is too short to spend
    confirming what can already be seen.
    """
    by_anchor: dict[Anchor, Question] = {}

    for note in state.notes:
        question = _question_for_note(note, state, checks)
        if question is not None:
            by_anchor[note.anchor] = question

    ordered = sorted(by_anchor.values(), key=lambda question: question.anchor.sort_key)
    return tuple(
        question.model_copy(update={"priority": score(question, state)}) for question in ordered
    )


def _question_for_note(
    note: Note, state: SessionState, checks: DataChecks | None
) -> Question | None:
    if note.state in (NoteState.CONFIRMED, NoteState.SET_ASIDE):
        return None

    if note.anchor.scope is AnchorScope.RELATIONSHIP:
        return _question_for_link(note, state, checks)

    if note.state is NoteState.OPEN:
        return _make(note.anchor, _kind_for(note), _open_seed(note, state))
    return _make(note.anchor, _kind_for(note), _unsure_seed(note, state))


def _question_for_link(
    note: Note, state: SessionState, checks: DataChecks | None
) -> Question | None:
    link = _link_for(state, note.anchor.target)
    if link is None:
        return _make(note.anchor, QuestionKind.RELATIONSHIP, _unsure_seed(note, state))

    verdict = _containment(link, checks)

    if verdict is not None and verdict.evidence is not None:
        rate = verdict.evidence.metrics.get("match_rate", 0.0)
        if rate >= FULL_MATCH and note.state is NoteState.UNSURE:
            return None
        if not verdict.passed:
            return _make(
                note.anchor,
                QuestionKind.CONTRADICTION,
                f"We think {link.name.lower()} belong together, but the figures do not "
                f"quite agree. {verdict.evidence.summary} Is that expected?",
                evidence=verdict.evidence,
            )

    if note.state is NoteState.OPEN:
        return _make(
            note.anchor,
            QuestionKind.RELATIONSHIP,
            f"We could not work out how {link.name.lower()} relate to each other. "
            f"Do they belong together, and how?",
        )
    return _make(note.anchor, QuestionKind.RELATIONSHIP, _unsure_seed(note, state))


def _containment(link: RelationshipOutline, checks: DataChecks | None) -> ValidationResult | None:
    if checks is None or not link.has_shared_column:
        return None

    assert link.from_column is not None  # noqa: S101 — guarded by has_shared_column
    assert link.to_column is not None  # noqa: S101 — guarded by has_shared_column

    return checks.check_containment(
        link.from_table, link.from_column, link.to_table, link.to_column
    )


# --- the agenda -----------------------------------------------------------------


def score(question: Question, state: SessionState) -> int:
    """How much rests on this answer. Higher is asked first.

    Explicit and testable: a base weight for the kind of gap, plus ten for every
    other line that leans on the same table.
    """
    return BASE_SCORES[question.kind] + DEPENDENCY_WEIGHT * dependents(question.anchor, state)


def dependents(anchor: Anchor, state: SessionState) -> int:
    """How many other lines lean on this one."""
    if anchor.scope is AnchorScope.OVERALL:
        return len(state.outline.table_ids())

    if anchor.scope is AnchorScope.TABLE:
        return sum(
            1
            for link in state.outline.relationships
            if anchor.target in (link.from_table, link.to_table)
        )

    return 0


def open_items(state: SessionState) -> list[Question]:
    """Every question still waiting, hardest-hitting first."""
    return sorted(
        (question for question in state.questions if question.state is QuestionState.OPEN),
        key=_agenda_key,
    )


def next_question(state: SessionState) -> Question | None:
    """The question to ask now, or None when nothing is left.

    Deterministic: the same state always yields the same question. Blocking gaps come
    before optional ones, then priority, then anchor, then id — no ties are left to
    dictionary order.
    """
    waiting = open_items(state)
    return waiting[0] if waiting else None


def coverage(state: SessionState) -> Coverage:
    """How far through the agenda the session is, blocking and non-blocking apart."""
    return Coverage(
        blocking=_count(question for question in state.questions if question.blocking),
        non_blocking=_count(question for question in state.questions if not question.blocking),
    )


def can_finish(state: SessionState) -> bool:
    """Whether every blocking question has been answered or deliberately set aside."""
    return coverage(state).can_finish


# --- changing the agenda --------------------------------------------------------


def mark_answered(state: SessionState, question_id: str) -> QuestionDelta:
    """Build the delta that marks a question answered.

    Raises:
        DomainError: if no question carries that id.
    """
    question = _require(state, question_id)
    return QuestionDelta(
        question_id=question_id,
        anchor=question.anchor,
        before=question,
        after=question.answered(),
    )


def mark_deferred(state: SessionState, question_id: str, reason: str) -> QuestionDelta:
    """Build the delta that sets a question aside, with the reason kept.

    Raises:
        DomainError: if no question carries that id, or no reason is given.
    """
    question = _require(state, question_id)
    return QuestionDelta(
        question_id=question_id,
        anchor=question.anchor,
        before=question,
        after=question.deferred(reason),
    )


def enqueue(state: SessionState, question: Question) -> QuestionDelta:
    """Build the delta that adds a question the session turned up along the way.

    Raises:
        DomainError: if a question with that id is already on the agenda.
    """
    if state.question(question.question_id) is not None:
        raise DomainError(
            "That question is already on the agenda.",
            details={"question_id": question.question_id},
        )

    return QuestionDelta(
        question_id=question.question_id,
        anchor=question.anchor,
        before=None,
        after=question.model_copy(update={"priority": score(question, state)}),
    )


# --- helpers --------------------------------------------------------------------


def _agenda_key(question: Question) -> tuple[int, int, tuple[int, str, str], str]:
    return (
        0 if question.blocking else 1,
        -question.priority,
        question.anchor.sort_key,
        question.question_id,
    )


def _count(questions: Iterable[Question]) -> CoverageCounts:
    total = answered = deferred = 0
    for question in questions:
        total += 1
        if question.state is QuestionState.ANSWERED:
            answered += 1
        elif question.state is QuestionState.DEFERRED:
            deferred += 1
    return CoverageCounts(total=total, answered=answered, deferred=deferred)


def _require(state: SessionState, question_id: str) -> Question:
    question = state.question(question_id)
    if question is None:
        raise DomainError(
            "That question is not on this session's agenda.",
            details={"question_id": question_id},
        )
    return question


def _make(
    anchor: Anchor,
    kind: QuestionKind,
    prompt_seed: str,
    evidence: Evidence | None = None,
) -> Question:
    return Question(
        question_id=f"q:{anchor}",
        anchor=anchor,
        kind=kind,
        prompt_seed=prompt_seed,
        evidence=evidence,
    )


def _link_for(state: SessionState, relationship_id: str) -> RelationshipOutline | None:
    for link in state.outline.relationships:
        if link.relationship_id == relationship_id:
            return link
    return None


def _kind_for(note: Note) -> QuestionKind:
    return {
        NoteKind.GRAIN: QuestionKind.MEANING,
        NoteKind.MEASURE_DEFINITION: QuestionKind.MEASURE,
        NoteKind.EXCLUSION: QuestionKind.EXCLUSION,
        NoteKind.RELATIONSHIP: QuestionKind.RELATIONSHIP,
        NoteKind.RULE: QuestionKind.FREE,
        NoteKind.FREE_NOTE: QuestionKind.FREE,
    }[note.kind]


def _subject(anchor: Anchor, state: SessionState) -> str:
    if anchor.scope is AnchorScope.OVERALL:
        return "this workbook"

    for sheet in state.outline.sheets:
        for table in sheet.tables:
            if table.table_id == anchor.target:
                return table.name
    return anchor.target


def _open_seed(note: Note, state: SessionState) -> str:
    return (
        f"We could not work out what one row of {_subject(note.anchor, state)} stands for. "
        f"What does each row mean?"
    )


def _unsure_seed(note: Note, state: SessionState) -> str:
    return (
        f"We read {_subject(note.anchor, state)} as: “{note.text}” "
        f"Is that right, or is it not quite how you would put it?"
    )

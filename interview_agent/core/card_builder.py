"""Builds the model card from a finished session's state.

The template's internals belong to the team that consumes the card, so this fills the
shape it declares and nothing more: an identity block, the meanings inline, and
references for anything too bulky to inline. Uncertainty is carried through rather
than tidied away — a line that ended unsure, open or set aside says so, and a question
deliberately set aside carries the reason it was.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from pydantic import BaseModel, Field

from interview_agent.domain.notes import Note, NoteState
from interview_agent.domain.questions import QuestionState
from interview_agent.domain.session import SessionState

SETTLED = frozenset({NoteState.CONFIRMED})
UNCERTAIN = frozenset({NoteState.UNSURE, NoteState.OPEN, NoteState.SET_ASIDE})

SCHEMA_VERSION = "0.1-placeholder"

EVIDENCE_KIND = "evidence"
CHANGE_LOG_KIND = "change_log"


class CardMeaning(BaseModel, frozen=True):
    """One agreed — or explicitly not agreed — statement, inline in the card."""

    anchor: str
    kind: str
    state: str
    text: str
    settled: bool
    manager_note: str | None = None
    evidence_ref: str | None = Field(
        default=None,
        description="Points at the reference holding what this was checked against.",
    )


class CardReference(BaseModel, frozen=True):
    """A pointer to something too bulky to inline.

    ``pointer`` is opaque on purpose: it stands in for a key in whatever store
    downstream ends up using, and nothing here interprets it.
    """

    ref_id: str
    kind: str
    pointer: str


class CardIdentity(BaseModel, frozen=True):
    """Which category this card describes, and which version of it this is."""

    category_id: str
    category_name: str
    version: int = Field(ge=1)
    created_at: datetime


class CardDocument(BaseModel, frozen=True):
    """The card, shaped as the template declares."""

    schema_version: str = SCHEMA_VERSION
    identity: CardIdentity
    meanings: tuple[CardMeaning, ...] = ()
    references: tuple[CardReference, ...] = ()
    open_items: tuple[str, ...] = Field(
        default=(),
        description="Questions deliberately left unanswered, with the reason given.",
    )

    def settled_meanings(self) -> tuple[CardMeaning, ...]:
        """Only what the manager actually confirmed."""
        return tuple(meaning for meaning in self.meanings if meaning.settled)

    def unsettled_meanings(self) -> tuple[CardMeaning, ...]:
        """Everything that ended uncertain, still carried."""
        return tuple(meaning for meaning in self.meanings if not meaning.settled)


TEMPLATE_KEYS = frozenset({"identity", "meanings", "references", "open_items"})
"""What the template declares the card must have. Checked against the template on start."""


def template_matches(template: Mapping[str, object]) -> bool:
    """Whether a template file still describes the card this builder produces.

    The template belongs to the team that consumes the card. If they change its shape
    and we do not, the readiness probe says so rather than the mismatch being found
    months later by whoever reads the card.
    """
    declared = {key for key in template if not key.startswith("_")}
    return declared >= TEMPLATE_KEYS


def build_card(state: SessionState, *, version: int, created_at: datetime) -> CardDocument:
    """Turn a finished session into a card.

    Deterministic for a given state and version: the same session always produces
    byte-identical output.
    """
    references: list[CardReference] = []
    meanings = tuple(_meaning(note, state, references) for note in state.notes)

    references.append(
        CardReference(
            ref_id="change_log",
            kind=CHANGE_LOG_KIND,
            pointer=f"session:{state.category_id}:v{version}:changes",
        )
    )

    return CardDocument(
        identity=CardIdentity(
            category_id=state.category_id,
            category_name=state.category_name,
            version=version,
            created_at=created_at,
        ),
        meanings=meanings,
        references=tuple(references),
        open_items=_open_items(state),
    )


def _meaning(note: Note, state: SessionState, references: list[CardReference]) -> CardMeaning:
    evidence_ref = _evidence_reference(note, state, references)

    return CardMeaning(
        anchor=str(note.anchor),
        kind=str(note.kind),
        state=str(note.state),
        text=note.text,
        settled=note.state in SETTLED,
        manager_note=note.manager_text,
        evidence_ref=evidence_ref,
    )


def _evidence_reference(
    note: Note, state: SessionState, references: list[CardReference]
) -> str | None:
    """Evidence is a pointer, not a payload — example values never travel in the card."""
    if note.evidence is None:
        return None

    ref_id = f"evidence:{note.anchor}"
    references.append(
        CardReference(
            ref_id=ref_id,
            kind=EVIDENCE_KIND,
            pointer=f"evidence:{state.category_id}:{note.anchor}",
        )
    )
    return ref_id


def _open_items(state: SessionState) -> tuple[str, ...]:
    return tuple(
        f"{question.prompt_seed} — set aside: {question.deferred_reason}"
        for question in state.questions
        if question.state is QuestionState.DEFERRED and question.deferred_reason
    )

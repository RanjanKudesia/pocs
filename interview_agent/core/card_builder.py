"""Builds the model card from a finished session's state.

The template's internals belong to another team, so this fills the shape it declares
and nothing more: an identity block, the meanings inline, and references for anything
bulky. Uncertainty is carried through rather than tidied away — a line that ended
unsure, open or set aside says so.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from interview_agent.domain.notes import NoteState
from interview_agent.domain.questions import QuestionState
from interview_agent.domain.session import SessionState

SETTLED = frozenset({NoteState.CONFIRMED})
UNCERTAIN = frozenset({NoteState.UNSURE, NoteState.OPEN, NoteState.SET_ASIDE})


class CardMeaning(BaseModel, frozen=True):
    """One agreed — or explicitly not agreed — statement, inline in the card."""

    anchor: str
    kind: str
    state: str
    text: str
    settled: bool
    manager_note: str | None = None


class CardReference(BaseModel, frozen=True):
    """A pointer to something too bulky to inline. The pointer is opaque here."""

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

    identity: CardIdentity
    meanings: tuple[CardMeaning, ...] = ()
    references: tuple[CardReference, ...] = ()
    open_items: tuple[str, ...] = Field(
        default=(),
        description="Questions deliberately left unanswered, with the reason given.",
    )


def build_card(state: SessionState, *, version: int, created_at: datetime) -> CardDocument:
    """Turn a finished session into a card. Deterministic for a given state."""
    meanings = tuple(
        CardMeaning(
            anchor=str(note.anchor),
            kind=str(note.kind),
            state=str(note.state),
            text=note.text,
            settled=note.state in SETTLED,
            manager_note=note.manager_text,
        )
        for note in state.notes
    )

    deferred = tuple(
        f"{question.prompt_seed} — set aside: {question.deferred_reason}"
        for question in state.questions
        if question.state is QuestionState.DEFERRED and question.deferred_reason
    )

    return CardDocument(
        identity=CardIdentity(
            category_id=state.category_id,
            category_name=state.category_name,
            version=version,
            created_at=created_at,
        ),
        meanings=meanings,
        references=(),
        open_items=deferred,
    )

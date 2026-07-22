"""Notes: one agreed — or not yet agreed — statement about the workbook."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.evidence import Evidence


class NoteKind(StrEnum):
    """What sort of statement a note is making."""

    GRAIN = "grain"
    MEASURE_DEFINITION = "measure_definition"
    EXCLUSION = "exclusion"
    RELATIONSHIP = "relationship"
    RULE = "rule"
    FREE_NOTE = "free_note"


class NoteState(StrEnum):
    """How settled a note is.

    Nothing reaches ``CONFIRMED`` except by a human saying so; the mapper never
    produces it.
    """

    CONFIRMED = "confirmed"
    UNSURE = "unsure"
    OPEN = "open"
    SET_ASIDE = "set_aside"


class Provenance(StrEnum):
    """Where a note's current content came from."""

    INFERRED_GRAPH = "inferred_graph"
    INFERRED_DATA = "inferred_data"
    MANAGER = "manager"
    SYSTEM = "system"


class Note(BaseModel, frozen=True):
    """One line of the understanding, addressed by its anchor.

    ``text`` is business language and nothing else — it is what the manager reads.
    An empty ``text`` means we have nothing to say yet, which pairs with
    ``NoteState.OPEN``.
    """

    anchor: Anchor
    kind: NoteKind
    state: NoteState
    text: str = Field(default="", description="The statement, in business language.")
    provenance: Provenance
    confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="How sure the upstream inference was. None once a human has spoken.",
    )
    evidence: Evidence | None = None
    manager_text: str | None = Field(
        default=None,
        description="Free text the manager added alongside the statement.",
    )

    def with_state(self, state: NoteState) -> Note:
        """Return a copy in a different state. Notes are never mutated in place."""
        return self.model_copy(update={"state": state})

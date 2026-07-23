"""The state one turn of the conversation carries through the graph."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import TypedDict

from pydantic import BaseModel, Field

from interview_agent.core.lookup import LookupResult
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change
from interview_agent.domain.notes import NoteState


class TurnKind(StrEnum):
    """What sort of thing the manager just did."""

    ANSWER = "answer"
    CORRECTION = "correction"
    DIRECT_EDIT = "direct_edit"
    LOOKUP_REQUEST = "lookup_request"
    NAVIGATION = "navigation"
    OTHER = "other"


class DirectEdit(BaseModel, frozen=True):
    """An edit made straight on the notes. Structurally tagged, so it never needs a model."""

    anchor: Anchor
    text: str | None = None
    state: NoteState | None = None


class Classification(BaseModel, frozen=True):
    """What intake decided, and whether a model was needed to decide it."""

    kind: TurnKind
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str = ""
    used_model: bool = False


class Proposal(BaseModel, frozen=True):
    """A change the agent is putting forward, before anything is committed."""

    proposal_id: str
    change: Change
    summary: str
    requires_confirmation: bool = False
    problems: tuple[str, ...] = ()
    evidence_summary: str | None = None


class TurnState(TypedDict, total=False):
    """Everything one turn knows. Nodes read what they need and add what they produce.

    Deliberately flat and serialisable: the checkpointer holds it between the
    confirmation gate and the manager's answer.
    """

    # what arrived
    session_id: str
    turn_id: str
    actor: str
    message: str
    edit: DirectEdit | None
    focus_anchor: str | None

    # what the nodes worked out
    classification: Classification
    proposal: Proposal | None
    clarification: str | None
    lookup: LookupResult | None

    # what happened
    committed_seq: int | None
    approved: bool | None
    rejection_reason: str | None

    # what goes back
    chat: str | None
    next_question_id: str | None
    error: str | None


TurnNode = Callable[[TurnState], Awaitable[TurnState]]
"""Every node is one asynchronous step over the turn state."""

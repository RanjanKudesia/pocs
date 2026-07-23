"""Questions: what is still open, and what the agenda is made of."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.evidence import Evidence
from interview_agent.errors import DomainError


class QuestionKind(StrEnum):
    """What sort of gap a question is trying to close."""

    MEANING = "meaning"
    MEASURE = "measure"
    CONTRADICTION = "contradiction"
    RELATIONSHIP = "relationship"
    EXCLUSION = "exclusion"
    FREE = "free"


class QuestionState(StrEnum):
    """Where a question is in its life."""

    OPEN = "open"
    ANSWERED = "answered"
    DEFERRED = "deferred"


BLOCKING_KINDS = frozenset({QuestionKind.MEANING, QuestionKind.MEASURE, QuestionKind.CONTRADICTION})
"""Kinds the session cannot finish without. Everything else is worth asking, not waiting for."""


class Question(BaseModel, frozen=True):
    """One thing we need the manager to tell us, addressed to the line it resolves.

    ``prompt_seed`` is what the question is *about*, in business language. The agent
    phrases it; the seed is what decides the subject, and it is written here rather
    than by a model.
    """

    question_id: str
    anchor: Anchor
    kind: QuestionKind
    prompt_seed: str = Field(description="What to ask about, in business language.")
    priority: int = Field(default=0, description="Higher is asked first. Computed by the policy.")
    state: QuestionState = QuestionState.OPEN
    deferred_reason: str | None = None
    evidence: Evidence | None = Field(
        default=None,
        description="What the workbook says, when the question exists because of a mismatch.",
    )

    @property
    def blocking(self) -> bool:
        """Whether the session cannot be finished while this is open."""
        return self.kind in BLOCKING_KINDS

    @property
    def resolved(self) -> bool:
        """Whether this no longer needs asking, whether answered or set aside."""
        return self.state is not QuestionState.OPEN

    def answered(self) -> Question:
        """Return a copy marked as answered."""
        return self.model_copy(update={"state": QuestionState.ANSWERED, "deferred_reason": None})

    def deferred(self, reason: str) -> Question:
        """Return a copy set aside, with the reason kept for the model card.

        Raises:
            DomainError: if no reason is given. Deferring without one leaves nothing
                to explain the gap when the card is read months later.
        """
        if not reason.strip():
            raise DomainError(
                "Setting a question aside needs a reason.",
                details={"question_id": self.question_id},
            )
        return self.model_copy(
            update={"state": QuestionState.DEFERRED, "deferred_reason": reason.strip()}
        )

"""Intake: decide what kind of turn this is. Deterministic first, model only if needed."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import Classification, TurnKind, TurnNode, TurnState
from interview_agent.core.coverage_policy import next_question

QUESTION_OPENERS = (
    "how many",
    "how much",
    "what is",
    "what are",
    "which",
    "who",
    "when",
    "where",
    "is there",
    "are there",
    "do we",
    "does the",
    "can you show",
    "show me",
    "list ",
    "count ",
    "how do",
    "why ",
)
"""Openings that make a turn look like a request about the figures rather than an answer."""

WHITESPACE = re.compile(r"\s+")


class TurnClassification(BaseModel):
    """What the model is allowed to say about a turn."""

    kind: TurnKind
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reason: str = ""


def build(deps: TurnDeps) -> TurnNode:
    """Build the intake node."""

    async def intake(state: TurnState) -> TurnState:
        """Classify the turn, reaching for the model only when the text is ambiguous."""
        deterministic = _without_a_model(state, deps)
        if deterministic is not None:
            return {"classification": deterministic}

        result = await deps.llm.complete(
            prompt_name="classify_turn",
            variables={
                "message": state.get("message", ""),
                "open_question": _open_question_text(deps),
                "focus_anchor": state.get("focus_anchor") or "none",
            },
            response_model=TurnClassification,
        )
        return {
            "classification": Classification(
                kind=result.parsed.kind,
                confidence=result.parsed.confidence,
                reason=result.parsed.reason,
                used_model=True,
            )
        }

    return intake


def _without_a_model(state: TurnState, deps: TurnDeps) -> Classification | None:
    """The cases we can settle by looking, so a normal turn costs one call fewer."""
    if state.get("edit") is not None:
        return Classification(
            kind=TurnKind.DIRECT_EDIT,
            reason="The edit arrived tagged as an edit.",
        )

    message = WHITESPACE.sub(" ", state.get("message", "")).strip()
    if not message:
        return Classification(kind=TurnKind.OTHER, reason="Nothing was said.")

    if _looks_like_a_question(message):
        return None

    if next_question(deps.working_copy.state) is not None:
        return Classification(
            kind=TurnKind.ANSWER,
            reason="A question was on the table and this is not itself a question.",
        )

    return None


def _looks_like_a_question(message: str) -> bool:
    lowered = message.lower()
    return lowered.endswith("?") or lowered.startswith(QUESTION_OPENERS)


def _open_question_text(deps: TurnDeps) -> str:
    question = next_question(deps.working_copy.state)
    return question.prompt_seed if question else "Nothing in particular."

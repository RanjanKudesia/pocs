"""Advance: ask the coverage policy what comes next. Never decides for itself."""

from __future__ import annotations

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import TurnNode, TurnState
from interview_agent.core.coverage_policy import next_question


def build(deps: TurnDeps) -> TurnNode:
    """Build the advance node."""

    async def advance(state: TurnState) -> TurnState:  # noqa: ARG001 — reads only the policy
        """Put the next question on the table, as the policy ranks it."""
        question = next_question(deps.working_copy.state)

        if question is None:
            return {"next_question_id": None}

        return {"next_question_id": question.question_id}

    return advance

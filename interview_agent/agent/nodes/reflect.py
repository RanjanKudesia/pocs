"""Reflect: say back in one line what just changed, and where to look."""

from __future__ import annotations

from pydantic import BaseModel

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import TurnNode, TurnState
from interview_agent.domain.changes import ChangeOrigin


class Reflection(BaseModel):
    """What the model is allowed to say back."""

    line: str


def build(deps: TurnDeps) -> TurnNode:
    """Build the reflect node."""

    async def reflect(state: TurnState) -> TurnState:
        """Turn what was recorded into one sentence for the conversation."""
        proposal = state.get("proposal")

        if state.get("committed_seq") is None or proposal is None:
            return {"chat": state.get("chat") or state.get("clarification")}

        if proposal.change.origin is ChangeOrigin.DIRECT_EDIT:
            # The manager wrote the words themselves. Saying them back is noise, and a
            # tagged edit is meant to cost nothing.
            return {"chat": None, "focus_anchor": state.get("focus_anchor")}

        result = await deps.llm.complete(
            prompt_name="reflect_change",
            variables={
                "summary": proposal.summary,
                "focus_anchor": state.get("focus_anchor") or "none",
            },
            response_model=Reflection,
        )

        return {"chat": result.parsed.line.strip(), "focus_anchor": state.get("focus_anchor")}

    return reflect

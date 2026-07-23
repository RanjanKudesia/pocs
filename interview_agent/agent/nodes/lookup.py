"""Lookup: choose one enumerated operation and run it. Never composes a query."""

from __future__ import annotations

from pydantic import BaseModel, Field

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import TurnNode, TurnState
from interview_agent.core.lookup import OPERATIONS
from interview_agent.errors import LookupRequestError
from interview_agent.logging import get_logger

log = get_logger(__name__)

CANNOT_ANSWER = (
    "I cannot answer that from the workbook. I can count rows, list what is in a "
    "column, show a few example rows, or tell you which values do not match up."
)


class LookupChoice(BaseModel):
    """What the model is allowed to ask for."""

    operation: str | None = None
    arguments: dict[str, str | int | dict[str, str]] = Field(default_factory=dict)
    cannot_answer: str | None = None


def build(deps: TurnDeps) -> TurnNode:
    """Build the lookup node."""

    async def lookup(state: TurnState) -> TurnState:
        """Pick a lookup, run it, and put the plain-English answer into the chat."""
        result = await deps.llm.complete(
            prompt_name="choose_lookup",
            variables={
                "message": state.get("message", ""),
                "operations": _describe_operations(),
                "tables": _describe_tables(deps),
            },
            response_model=LookupChoice,
        )
        choice = result.parsed

        if choice.cannot_answer or not choice.operation:
            return {"lookup": None, "chat": CANNOT_ANSWER}

        try:
            found = deps.lookups.run(choice.operation, choice.arguments)
        except LookupRequestError as exc:
            log.info("lookup.refused", operation=choice.operation, reason=exc.code)
            return {"lookup": None, "chat": f"{exc.message} {CANNOT_ANSWER}"}

        log.info("lookup.answered", operation=found.operation)
        return {"lookup": found, "chat": found.summary}

    return lookup


def _describe_operations() -> str:
    lines = []
    for spec in OPERATIONS.values():
        takes = ", ".join(spec.required)
        optional = f" (optionally {', '.join(spec.optional)})" if spec.optional else ""
        lines.append(f"- {spec.operation}: {spec.description} Takes: {takes}{optional}.")
    return "\n".join(lines)


def _describe_tables(deps: TurnDeps) -> str:
    lines = []
    for table in deps.checks.workbook.tables:
        lines.append(f"- {table.table_id}: {', '.join(table.column_names())}")
    return "\n".join(lines)

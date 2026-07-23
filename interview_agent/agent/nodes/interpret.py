"""Interpret: turn what the manager said into a proposed change to named lines.

Proposals only. Nothing here commits, and an anchor the manager never mentioned is
never named — an unknown one becomes a question back, not a guess.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import Proposal, TurnNode, TurnState
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.core.validation.format import validate_note_format
from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.domain.changes import ChangeOrigin, NoteDelta, QuestionDelta
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import SessionState
from interview_agent.errors import InvalidAnchorError
from interview_agent.logging import get_logger

log = get_logger(__name__)

SUMMARY_LIMIT = 120


class Interpretation(BaseModel):
    """What the model is allowed to propose."""

    anchors: list[str] = Field(default_factory=list)
    text: str | None = None
    state: str | None = None
    kind: str | None = Field(
        default=None,
        description="Only for a line that does not exist yet, e.g. an exclusion.",
    )
    clarification: str | None = None
    note: str | None = None


def build(deps: TurnDeps) -> TurnNode:
    """Build the interpret node."""

    async def interpret(state: TurnState) -> TurnState:
        """Ask the model what the manager meant, then check it named only real lines."""
        session_state = deps.working_copy.state
        focus = _focus(state, deps)

        result = await deps.llm.complete(
            prompt_name="interpret_answer",
            variables={
                "message": state.get("message", ""),
                "focus_anchor": str(focus) if focus else "none",
                "current_text": _current_text(deps, focus),
                "known_anchors": "\n".join(f"- {a}" for a in session_state.anchors()),
                "question": _open_question(deps),
            },
            response_model=Interpretation,
        )

        return _to_proposal(result.parsed, state, deps, focus)

    return interpret


def _to_proposal(
    interpretation: Interpretation,
    state: TurnState,
    deps: TurnDeps,
    focus: Anchor | None,
) -> TurnState:
    if interpretation.clarification:
        return {"proposal": None, "clarification": interpretation.clarification}

    anchors, unknown = _resolve(interpretation.anchors, deps)

    if unknown:
        log.info("interpret.unknown_anchor", anchors=unknown)
        return {
            "proposal": None,
            "clarification": (
                "I am not sure which line you mean. Could you tell me which table or "
                "which link you are talking about?"
            ),
        }

    if not anchors or interpretation.text is None:
        return {
            "proposal": None,
            "clarification": (
                "I did not follow that well enough to write it down. Could you say it "
                "again, naming the table you mean?"
            ),
        }

    deltas = tuple(_delta(deps, anchor, interpretation) for anchor in anchors)
    question_deltas = _answered_questions(deps, anchors)

    problems = _format_problems(deps, deltas)

    change = deps.engine.draft(
        anchors=tuple(anchors),
        deltas=deltas,
        question_deltas=question_deltas,
        origin=ChangeOrigin.CHAT,
        actor=state.get("actor", "unknown"),
        reason=state.get("message", "")[:200],
    )

    return {
        "proposal": Proposal(
            proposal_id=str(uuid.uuid4()),
            change=change,
            summary=_summarise(anchors, interpretation.text),
            problems=problems,
        ),
        "clarification": None,
        "focus_anchor": str(anchors[0]) if anchors else (str(focus) if focus else None),
    }


def _resolve(raw: list[str], deps: TurnDeps) -> tuple[list[Anchor], list[str]]:
    """Turn what the model named into anchors, refusing anything we cannot place.

    A line that does not exist yet is allowed — a manager may tell us something nobody
    thought to ask about — but only on a table or link the workbook actually has. That
    is the difference between adding a note and inventing a table.
    """
    state = deps.working_copy.state
    known = set(state.anchors())
    resolved: list[Anchor] = []
    unknown: list[str] = []

    for candidate in raw:
        try:
            anchor = Anchor.parse(candidate)
        except InvalidAnchorError:
            unknown.append(candidate)
            continue

        if anchor in known or _addresses_something_real(anchor, state):
            resolved.append(anchor)
        else:
            unknown.append(candidate)

    return resolved, unknown


def _addresses_something_real(anchor: Anchor, state: SessionState) -> bool:
    """Whether a line we do not have yet would at least hang off something we do."""
    if anchor.scope is AnchorScope.OVERALL:
        return True
    if anchor.scope is AnchorScope.TABLE:
        return anchor.target in state.outline.table_ids()

    return any(link.relationship_id == anchor.target for link in state.outline.relationships)


def _delta(deps: TurnDeps, anchor: Anchor, interpretation: Interpretation) -> NoteDelta:
    text = (interpretation.text or "").strip()
    before = deps.working_copy.state.note_for(anchor)

    if before is not None:
        after = before.model_copy(
            update={
                "text": text,
                "state": _state_for(interpretation.state),
                "provenance": Provenance.MANAGER,
                "confidence": None,
                "manager_text": interpretation.note or before.manager_text,
            }
        )
    else:
        after = Note(
            anchor=anchor,
            kind=_kind_for(interpretation.kind, anchor),
            state=_state_for(interpretation.state),
            text=text,
            provenance=Provenance.MANAGER,
            manager_text=interpretation.note,
        )

    return NoteDelta(anchor=anchor, before=before, after=after)


def _kind_for(raw: str | None, anchor: Anchor) -> NoteKind:
    """What sort of line this is. The facet is a better clue than anything a model says."""
    if raw:
        try:
            return NoteKind(raw)
        except ValueError:
            pass

    by_facet = {
        "meaning": NoteKind.GRAIN,
        "exclusions": NoteKind.EXCLUSION,
        "exclusion": NoteKind.EXCLUSION,
        "rule": NoteKind.RULE,
        "rules": NoteKind.RULE,
        "status": NoteKind.RELATIONSHIP,
        "definition": NoteKind.MEASURE_DEFINITION,
    }
    return by_facet.get(anchor.facet, NoteKind.FREE_NOTE)


def _state_for(raw: str | None) -> NoteState:
    try:
        return NoteState(raw) if raw else NoteState.CONFIRMED
    except ValueError:
        return NoteState.CONFIRMED


def _answered_questions(deps: TurnDeps, anchors: list[Anchor]) -> tuple[QuestionDelta, ...]:
    session_state = deps.working_copy.state
    deltas: list[QuestionDelta] = []

    for anchor in anchors:
        for question in session_state.questions_for(anchor):
            if not question.resolved:
                deltas.append(mark_answered(session_state, question.question_id))

    return tuple(deltas)


def _format_problems(deps: TurnDeps, deltas: tuple[NoteDelta, ...]) -> tuple[str, ...]:
    problems: list[str] = []

    for delta in deltas:
        if delta.after is None:
            continue
        verdict = validate_note_format(
            delta.after, deps.working_copy.state, max_text_length=deps.max_note_text_chars
        )
        if not verdict.passed:
            problems.append(verdict.message)

    return tuple(problems)


def _summarise(anchors: list[Anchor], text: str) -> str:
    where = ", ".join(str(anchor) for anchor in anchors)
    shortened = text if len(text) <= SUMMARY_LIMIT else text[: SUMMARY_LIMIT - 3] + "..."
    return f"set {where} to “{shortened}”"


def _focus(state: TurnState, deps: TurnDeps) -> Anchor | None:
    raw = state.get("focus_anchor")
    if raw:
        try:
            return Anchor.parse(raw)
        except InvalidAnchorError:
            return None

    question = next_question(deps.working_copy.state)
    return question.anchor if question else None


def _current_text(deps: TurnDeps, focus: Anchor | None) -> str:
    if focus is None:
        return "nothing yet"
    note = deps.working_copy.state.note_for(focus)
    return note.text if note and note.text else "nothing yet"


def _open_question(deps: TurnDeps) -> str:
    question = next_question(deps.working_copy.state)
    return question.prompt_seed if question else "Nothing in particular."

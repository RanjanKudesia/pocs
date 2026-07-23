"""Propose: commit what is clearly right, and stop for anything that is not.

The commit still happens through the commit engine — this node decides only whether
the manager has to say yes first.
"""

from __future__ import annotations

import uuid

from langgraph.types import interrupt

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.state import Proposal, TurnNode, TurnState
from interview_agent.core.coverage_policy import mark_answered
from interview_agent.core.validation.format import validate_note_format
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta, QuestionDelta
from interview_agent.domain.notes import NoteState
from interview_agent.errors import InterviewAgentError
from interview_agent.logging import get_logger

log = get_logger(__name__)

SINGLE_ANCHOR = 1


def build(deps: TurnDeps) -> TurnNode:
    """Build the propose node."""

    async def propose(state: TurnState) -> TurnState:
        """Commit a clean single-line change, or interrupt for confirmation."""
        proposal = state.get("proposal") or _from_direct_edit(state, deps)

        if proposal is None:
            return {"committed_seq": None}

        verdict = deps.engine.propose(proposal.change)
        needs_confirmation = (
            bool(proposal.problems)
            or not verdict.accepted
            or verdict.requires_confirmation
            or len(proposal.change.anchors) > SINGLE_ANCHOR
        )

        decided = proposal.model_copy(
            update={
                "requires_confirmation": needs_confirmation,
                "problems": proposal.problems or verdict.problems,
                "evidence_summary": (
                    verdict.blast_radius.message if verdict.blast_radius else None
                ),
            }
        )

        if not needs_confirmation:
            return _commit(deps, decided)

        answer = interrupt(decided.model_dump(mode="json"))
        return _resume(deps, decided, answer)

    return propose


def _resume(deps: TurnDeps, proposal: Proposal, answer: object) -> TurnState:
    approved, reason = _read_answer(answer)

    if not approved:
        log.info("proposal.rejected", proposal_id=proposal.proposal_id)
        return {
            "proposal": proposal,
            "approved": False,
            "rejection_reason": reason,
            "committed_seq": None,
            "chat": "Left as it was.",
        }

    confirmed = proposal.change.model_copy(update={"confirmed_by_manager": True})
    return {**_commit(deps, proposal.model_copy(update={"change": confirmed})), "approved": True}


def _commit(deps: TurnDeps, proposal: Proposal) -> TurnState:
    try:
        result = deps.engine.commit(proposal.change)
    except InterviewAgentError as exc:
        log.warning("proposal.refused", proposal_id=proposal.proposal_id, code=exc.code)
        return {
            "proposal": proposal,
            "committed_seq": None,
            "error": exc.message,
            "chat": exc.message,
        }

    return {
        "proposal": proposal,
        "committed_seq": result.seq,
        "focus_anchor": str(result.change.anchors[0]) if result.change.anchors else None,
    }


def _read_answer(answer: object) -> tuple[bool, str | None]:
    if isinstance(answer, dict):
        return bool(answer.get("approved")), answer.get("reason")
    return bool(answer), None


def _from_direct_edit(state: TurnState, deps: TurnDeps) -> Proposal | None:
    """Build the change a tagged edit describes. No model is involved at any point."""
    edit = state.get("edit")
    if edit is None:
        return None

    before = deps.working_copy.state.note_for(edit.anchor)
    if before is None:
        return None

    after = before.model_copy(
        update={
            "text": before.text if edit.text is None else edit.text.strip(),
            "state": edit.state or NoteState.CONFIRMED,
            "provenance": before.provenance,
            "manager_text": before.manager_text,
        }
    )
    verdict = validate_note_format(
        after, deps.working_copy.state, max_text_length=deps.max_note_text_chars
    )

    change = deps.engine.draft(
        anchors=(edit.anchor,),
        deltas=(NoteDelta(anchor=edit.anchor, before=before, after=after),),
        question_deltas=_answered(deps, edit.anchor),
        origin=ChangeOrigin.DIRECT_EDIT,
        actor=state.get("actor", "unknown"),
        reason="Edited directly on the notes.",
    )

    return Proposal(
        proposal_id=str(uuid.uuid4()),
        change=change,
        summary=f"edited {edit.anchor}",
        problems=() if verdict.passed else (verdict.message,),
    )


def _answered(deps: TurnDeps, anchor: Anchor) -> tuple[QuestionDelta, ...]:
    session_state = deps.working_copy.state
    return tuple(
        mark_answered(session_state, question.question_id)
        for question in session_state.questions_for(anchor)
        if not question.resolved
    )

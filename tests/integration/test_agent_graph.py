"""The whole turn: routing, the confirmation gate, and how many model calls it costs."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.types import Command

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.graph import build_graph
from interview_agent.agent.nodes.intake import TurnClassification
from interview_agent.agent.nodes.interpret import Interpretation
from interview_agent.agent.nodes.lookup import LookupChoice
from interview_agent.agent.nodes.reflect import Reflection
from interview_agent.agent.state import DirectEdit, TurnKind, TurnState
from interview_agent.core.coverage_policy import next_question
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import NoteState
from interview_agent.errors import LLMTimeoutError
from tests.fakes.fake_llm import FakeLLM

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SHOPS = Anchor.parse("shops.meaning")
CONFIRMED_WORDING = "Each row is one product, in one shop, for one week."


@pytest.fixture
def graph(deps: TurnDeps) -> Any:
    return build_graph(deps)


def _config(turn: str = "turn-1") -> dict[str, Any]:
    return {"configurable": {"thread_id": turn}}


def _turn(**overrides: object) -> TurnState:
    base: TurnState = {
        "session_id": "sess-test",
        "turn_id": "turn-1",
        "actor": "alex.manager",
        "message": "",
    }
    base.update(overrides)  # type: ignore[typeddict-item]  # test builder
    return base


def _answer(llm: FakeLLM, anchors: list[str] = [str(WEEKLY_SALES)]) -> None:  # noqa: B006
    llm.queue(
        Interpretation(anchors=anchors, text=CONFIRMED_WORDING, state="confirmed"),
        Reflection(line="Recorded what one row of Weekly Sales stands for."),
    )


# --- a normal turn ---------------------------------------------------------------


async def test_full_turn_makes_exactly_two_llm_calls(graph: Any, llm: FakeLLM) -> None:
    """Intake settles the normal case by looking, so only interpret and reflect cost a call."""
    _answer(llm)

    result = await graph.ainvoke(_turn(message="Yes, that is exactly right."), _config())

    assert llm.call_count == 2
    assert llm.prompts_used == ["interpret_answer", "reflect_change"]
    assert result["committed_seq"] == 1


async def test_a_normal_turn_commits_and_says_what_it_did(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    _answer(llm)

    result = await graph.ainvoke(_turn(message="Yes, that is exactly right."), _config())

    note = deps.working_copy.state.note_for(WEEKLY_SALES)
    assert note is not None
    assert note.text == CONFIRMED_WORDING
    assert note.state is NoteState.CONFIRMED
    assert result["chat"] == "Recorded what one row of Weekly Sales stands for."
    assert result["focus_anchor"] == str(WEEKLY_SALES)


async def test_a_turn_ends_by_asking_the_policy_what_is_next(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    _answer(llm)

    result = await graph.ainvoke(_turn(message="Yes, that is right."), _config())

    expected = next_question(deps.working_copy.state)
    assert expected is not None
    assert result["next_question_id"] == expected.question_id
    assert expected.anchor != WEEKLY_SALES, "the answered question is off the agenda"


# --- direct edits ----------------------------------------------------------------


async def test_direct_edit_commits_without_a_model(graph: Any, llm: FakeLLM) -> None:
    llm.queue(Reflection(line="Recorded your wording for Weekly Sales."))

    result = await graph.ainvoke(
        _turn(edit=DirectEdit(anchor=WEEKLY_SALES, text=CONFIRMED_WORDING)), _config()
    )

    assert result["committed_seq"] == 1
    assert llm.prompts_used == ["reflect_change"], "no interpretation is needed for a tagged edit"


# --- the confirmation gate -------------------------------------------------------


async def test_propose_interrupts_on_multi_anchor_change(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    _answer(llm, anchors=[str(WEEKLY_SALES), str(SHOPS)])

    result = await graph.ainvoke(_turn(message="Both of those are per week."), _config())

    assert "__interrupt__" in result
    assert deps.working_copy.log.entries == ()


async def test_propose_interrupts_on_failed_validation(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(Interpretation(anchors=[str(WEEKLY_SALES)], text="sales", state="confirmed"))

    result = await graph.ainvoke(_turn(message="sales"), _config())

    assert "__interrupt__" in result
    assert len(deps.working_copy.log) == 0


async def test_propose_commits_directly_on_clean_single_anchor_change(
    graph: Any, llm: FakeLLM
) -> None:
    _answer(llm)

    result = await graph.ainvoke(_turn(message="Yes."), _config())

    assert "__interrupt__" not in result
    assert result["committed_seq"] == 1


async def test_interrupt_resume_with_approval_commits(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    _answer(llm, anchors=[str(WEEKLY_SALES), str(SHOPS)])
    config = _config()
    await graph.ainvoke(_turn(message="Both of those are per week."), config)

    result = await graph.ainvoke(Command(resume={"approved": True}), config)

    assert result["committed_seq"] == 1
    assert len(deps.working_copy.log) == 1
    assert deps.working_copy.log.entries[0].confirmed_by_manager is True


async def test_interrupt_resume_with_rejection_discards(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    _answer(llm, anchors=[str(WEEKLY_SALES), str(SHOPS)])
    before = deps.working_copy.state
    config = _config()
    await graph.ainvoke(_turn(message="Both of those are per week."), config)

    result = await graph.ainvoke(
        Command(resume={"approved": False, "reason": "Only the first one."}), config
    )

    assert result["committed_seq"] is None
    assert result["approved"] is False
    assert deps.working_copy.state == before
    assert len(deps.working_copy.log) == 0, "a rejected proposal consumes no sequence number"
    assert deps.working_copy.log.next_seq() == 1


# --- lookups and other turns -----------------------------------------------------


async def test_a_lookup_turn_answers_without_touching_the_notes(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        TurnClassification(kind=TurnKind.LOOKUP_REQUEST, reason="a question about the figures"),
        LookupChoice(operation="count_rows", arguments={"table": "weekly_sales"}),
    )

    result = await graph.ainvoke(_turn(message="How many rows are in Weekly Sales?"), _config())

    assert "1,100 rows" in (result["chat"] or "")
    assert result.get("committed_seq") is None
    assert len(deps.working_copy.log) == 0


async def test_small_talk_just_moves_the_agenda_on(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    result = await graph.ainvoke(_turn(message="   "), _config())

    assert result["next_question_id"]
    assert llm.call_count == 0
    assert len(deps.working_copy.log) == 0


# --- failure ---------------------------------------------------------------------


async def test_llm_failure_surfaces_readable_error_and_leaves_state_unchanged(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    before = deps.working_copy.state
    llm.queue(LLMTimeoutError("The model did not answer in time."))

    with pytest.raises(LLMTimeoutError, match="did not answer"):
        await graph.ainvoke(_turn(message="Yes, that is right."), _config())

    assert deps.working_copy.state == before
    assert len(deps.working_copy.log) == 0


async def test_a_turn_with_nothing_to_propose_commits_nothing(
    graph: Any, deps: TurnDeps, llm: FakeLLM
) -> None:
    """Interpret asked for clarification, so propose has nothing to put forward."""
    llm.queue(Interpretation(clarification="Which table do you mean?"))

    result = await graph.ainvoke(_turn(message="that one over there"), _config())

    assert result["committed_seq"] is None
    assert result["chat"] == "Which table do you mean?"
    assert len(deps.working_copy.log) == 0


async def test_a_direct_edit_to_a_line_we_do_not_have_changes_nothing(
    graph: Any, deps: TurnDeps
) -> None:
    result = await graph.ainvoke(
        _turn(edit=DirectEdit(anchor=Anchor.parse("ghost_table.meaning"), text="Anything.")),
        _config(),
    )

    assert result["committed_seq"] is None
    assert len(deps.working_copy.log) == 0


async def test_a_bare_approval_is_read_as_approval(graph: Any, llm: FakeLLM) -> None:
    """The frontend may resume with a plain boolean rather than an envelope."""
    _answer(llm, anchors=[str(WEEKLY_SALES), str(SHOPS)])
    config = _config()
    await graph.ainvoke(_turn(message="Both of those are per week."), config)

    result = await graph.ainvoke(Command(resume=True), config)

    assert result["committed_seq"] == 1


async def test_a_commit_the_engine_refuses_is_reported_not_swallowed(
    graph: Any, deps: TurnDeps
) -> None:
    """An edit that would change nothing is refused, and the node says so rather than crashing."""
    anchor = Anchor.parse("rel.sales_to_shops.status")
    note = deps.working_copy.state.note_for(anchor)
    assert note is not None
    assert deps.working_copy.state.questions_for(anchor) == (), "no question hangs off this line"

    config = _config()
    await graph.ainvoke(
        _turn(edit=DirectEdit(anchor=anchor, text=note.text, state=note.state)), config
    )
    result = await graph.ainvoke(Command(resume={"approved": True}), config)

    assert result["committed_seq"] is None
    assert "exactly as it is" in (result["error"] or "")
    assert result["chat"] == result["error"]
    assert len(deps.working_copy.log) == 0

"""Each node on its own, with a scripted model and fake ports."""

from __future__ import annotations

from interview_agent.agent.deps import TurnDeps
from interview_agent.agent.nodes import advance, intake, interpret, lookup, reflect
from interview_agent.agent.nodes.intake import TurnClassification
from interview_agent.agent.nodes.interpret import Interpretation
from interview_agent.agent.nodes.lookup import LookupChoice
from interview_agent.agent.nodes.reflect import Reflection
from interview_agent.agent.state import DirectEdit, Proposal, TurnKind, TurnState
from interview_agent.core.coverage_policy import mark_answered, next_question
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change, ChangeOrigin, NoteDelta
from interview_agent.domain.notes import NoteKind, NoteState, Provenance
from tests.fakes.fake_llm import FakeLLM

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SHOPS = Anchor.parse("shops.meaning")


def _turn(**overrides: object) -> TurnState:
    base: TurnState = {
        "session_id": "sess-test",
        "turn_id": "turn-1",
        "actor": "alex.manager",
        "message": "",
    }
    base.update(overrides)  # type: ignore[typeddict-item]  # test builder, keys are checked below
    return base


# --- intake ----------------------------------------------------------------------


async def test_direct_edit_bypasses_llm(deps: TurnDeps, llm: FakeLLM) -> None:
    node = intake.build(deps)

    result = await node(_turn(edit=DirectEdit(anchor=WEEKLY_SALES, text="One row per week.")))

    assert result["classification"].kind is TurnKind.DIRECT_EDIT
    assert result["classification"].used_model is False
    assert llm.call_count == 0


async def test_intake_classifies_answer_to_open_question_without_a_model(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    node = intake.build(deps)

    result = await node(_turn(message="Each row is one product in one shop for one week."))

    assert result["classification"].kind is TurnKind.ANSWER
    assert result["classification"].used_model is False
    assert llm.call_count == 0


async def test_intake_classifies_lookup_request(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(TurnClassification(kind=TurnKind.LOOKUP_REQUEST, confidence=0.9, reason="asks"))
    node = intake.build(deps)

    result = await node(_turn(message="How many rows are in Weekly Sales?"))

    assert result["classification"].kind is TurnKind.LOOKUP_REQUEST
    assert result["classification"].used_model is True
    assert llm.prompts_used == ["classify_turn"]


async def test_intake_treats_an_empty_turn_as_nothing(deps: TurnDeps, llm: FakeLLM) -> None:
    node = intake.build(deps)

    result = await node(_turn(message="   "))

    assert result["classification"].kind is TurnKind.OTHER
    assert llm.call_count == 0


# --- interpret -------------------------------------------------------------------


async def test_interpret_produces_change_naming_expected_anchor(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=[str(WEEKLY_SALES)],
            text="Each row is one product, in one shop, for one week.",
            state="confirmed",
        )
    )
    node = interpret.build(deps)

    result = await node(_turn(message="Yes, that is right."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.anchors == (WEEKLY_SALES,)
    assert proposal.change.deltas[0].after is not None
    assert proposal.change.deltas[0].after.state is NoteState.CONFIRMED
    assert proposal.change.seq is None, "interpret proposes; it never commits"


async def test_interpret_unknown_anchor_asks_for_clarification(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(anchors=["invented_table.meaning"], text="Something.", state="confirmed")
    )
    node = interpret.build(deps)

    result = await node(_turn(message="The other one is about deliveries."))

    assert result["proposal"] is None
    assert "not sure which line" in (result["clarification"] or "")


async def test_interpret_rejects_an_anchor_that_is_not_even_well_formed(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(Interpretation(anchors=["Weekly Sales!"], text="Something.", state="confirmed"))
    node = interpret.build(deps)

    result = await node(_turn(message="It is about sales."))

    assert result["proposal"] is None
    assert result["clarification"]


async def test_interpret_never_names_unnamed_anchors(deps: TurnDeps, llm: FakeLLM) -> None:
    """The model is told about one table and answers about one table."""
    llm.queue(
        Interpretation(
            anchors=[str(WEEKLY_SALES)],
            text="Each row is one product, in one shop, for one week.",
            state="confirmed",
        )
    )
    node = interpret.build(deps)

    result = await node(_turn(message="Weekly Sales is one row per product per shop per week."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.touched_anchors() == {WEEKLY_SALES}
    assert SHOPS not in proposal.change.touched_anchors()


async def test_interpret_passes_the_clarification_through(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(Interpretation(clarification="Do you mean Weekly Sales or Summary?"))
    node = interpret.build(deps)

    result = await node(_turn(message="that one"))

    assert result["proposal"] is None
    assert result["clarification"] == "Do you mean Weekly Sales or Summary?"


async def test_interpret_asks_again_when_it_has_no_wording(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(Interpretation(anchors=[str(WEEKLY_SALES)], text=None))
    node = interpret.build(deps)

    result = await node(_turn(message="mm"))

    assert result["proposal"] is None
    assert "say it again" in (result["clarification"] or "")


async def test_interpret_marks_the_open_question_answered(deps: TurnDeps, llm: FakeLLM) -> None:
    question = next_question(deps.working_copy.state)
    assert question is not None
    llm.queue(
        Interpretation(
            anchors=[str(question.anchor)],
            text="Each row is one product, in one shop, for one week.",
            state="confirmed",
        )
    )
    node = interpret.build(deps)

    result = await node(_turn(message="Yes."))

    proposal = result["proposal"]
    assert proposal is not None
    assert [d.question_id for d in proposal.change.question_deltas] == [question.question_id]


async def test_interpret_reports_a_format_problem_rather_than_hiding_it(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(Interpretation(anchors=[str(WEEKLY_SALES)], text="sales", state="confirmed"))
    node = interpret.build(deps)

    result = await node(_turn(message="sales"))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.problems


# --- lookup ----------------------------------------------------------------------


async def test_lookup_node_returns_plain_english(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(
        LookupChoice(
            operation="list_missing_values",
            arguments={
                "from_table": "weekly_sales",
                "from_column": "product_code",
                "to_table": "product_list",
                "to_column": "product_code",
            },
        )
    )
    node = lookup.build(deps)

    result = await node(_turn(message="Which product codes are missing?"))

    assert result["lookup"] is not None
    assert "47" in (result["chat"] or "")
    assert result["chat"] == result["lookup"].summary


async def test_lookup_node_refuses_an_operation_it_does_not_have(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(LookupChoice(operation="run_sql", arguments={"sql": "select 1"}))
    node = lookup.build(deps)

    result = await node(_turn(message="Run this query for me."))

    assert result["lookup"] is None
    assert "cannot answer" in (result["chat"] or "").lower()


async def test_lookup_node_says_so_when_nothing_fits(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(LookupChoice(cannot_answer="Nothing here can tell you that."))
    node = lookup.build(deps)

    result = await node(_turn(message="What will next quarter look like?"))

    assert result["lookup"] is None
    assert result["chat"]


# --- reflect and advance ---------------------------------------------------------


async def test_reflect_returns_single_line_and_focus_anchor(deps: TurnDeps, llm: FakeLLM) -> None:
    llm.queue(Reflection(line="Recorded that each row is one product in one shop for one week."))
    node = reflect.build(deps)
    proposal = Proposal(
        proposal_id="p-1",
        change=_confirm_change(deps),
        summary="set weekly_sales.meaning",
    )

    result = await node(_turn(proposal=proposal, committed_seq=1, focus_anchor=str(WEEKLY_SALES)))

    assert (result["chat"] or "").count(".") == 1
    assert result["focus_anchor"] == str(WEEKLY_SALES)


async def test_reflect_says_nothing_new_when_nothing_was_committed(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    node = reflect.build(deps)

    result = await node(_turn(clarification="Which table do you mean?", committed_seq=None))

    assert result["chat"] == "Which table do you mean?"
    assert llm.call_count == 0


async def test_advance_returns_next_question_from_policy(deps: TurnDeps, llm: FakeLLM) -> None:
    expected = next_question(deps.working_copy.state)
    assert expected is not None
    node = advance.build(deps)

    result = await node(_turn())

    assert result["next_question_id"] == expected.question_id
    assert llm.call_count == 0, "the agenda is code, not a model"


async def test_advance_returns_nothing_when_the_agenda_is_empty(deps: TurnDeps) -> None:
    """Answer every question through the one commit path, then there is nothing left."""
    while (question := next_question(deps.working_copy.state)) is not None:
        deps.engine.commit(
            deps.engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_answered(deps.working_copy.state, question.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )

    result = await advance.build(deps)(_turn())

    assert result["next_question_id"] is None


def _confirm_change(deps: TurnDeps) -> Change:
    note = deps.working_copy.state.note_for(WEEKLY_SALES)
    assert note is not None

    return deps.engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(
            NoteDelta(anchor=WEEKLY_SALES, before=note, after=note.with_state(NoteState.CONFIRMED)),
        ),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
    )


async def test_intake_asks_the_model_when_nothing_is_on_the_agenda(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    """With no open question, a bare statement is genuinely ambiguous, so the model decides."""
    while (question := next_question(deps.working_copy.state)) is not None:
        deps.engine.commit(
            deps.engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_answered(deps.working_copy.state, question.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )
    llm.queue(TurnClassification(kind=TurnKind.OTHER, reason="nothing to do with the notes"))

    result = await intake.build(deps)(_turn(message="Thanks, that was useful."))

    assert result["classification"].used_model is True


async def test_interpret_adds_a_line_that_was_not_there_before(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    """A manager can tell us something nobody thought to ask about."""
    anchor = Anchor.parse("weekly_sales.exclusions")
    llm.queue(
        Interpretation(
            anchors=[str(anchor)],
            text="Staff purchases are left out of these figures.",
            state="confirmed",
            kind="exclusion",
        )
    )

    result = await interpret.build(deps)(_turn(message="Staff purchases are not in there."))

    proposal = result["proposal"]
    assert proposal is not None
    delta = proposal.change.deltas[0]
    assert delta.before is None, "the line did not exist before"
    assert delta.after is not None
    assert delta.after.kind is NoteKind.EXCLUSION
    assert delta.after.provenance is Provenance.MANAGER


async def test_interpret_infers_the_kind_of_a_new_line_from_its_anchor(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    """The facet is a better clue than anything the model volunteers."""
    llm.queue(
        Interpretation(
            anchors=["shops.exclusions"],
            text="Concession counters inside other shops are not listed.",
            state="confirmed",
        )
    )

    result = await interpret.build(deps)(_turn(message="Concessions are not in there."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.deltas[0].after is not None
    assert proposal.change.deltas[0].after.kind is NoteKind.EXCLUSION


async def test_interpret_still_refuses_a_line_on_a_table_we_do_not_have(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    """Adding a note is allowed; inventing a table is not."""
    llm.queue(
        Interpretation(
            anchors=["deliveries.meaning"],
            text="One row per delivery.",
            state="confirmed",
            kind="grain",
        )
    )

    result = await interpret.build(deps)(_turn(message="Deliveries is one row per drop."))

    assert result["proposal"] is None
    assert "not sure which line" in (result["clarification"] or "")


async def test_interpret_falls_back_to_confirmed_for_a_state_it_cannot_read(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=[str(WEEKLY_SALES)],
            text="Each row is one product, in one shop, for one week.",
            state="definitely-yes",
        )
    )

    result = await interpret.build(deps)(_turn(message="Yes."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.deltas[0].after is not None
    assert proposal.change.deltas[0].after.state is NoteState.CONFIRMED


async def test_interpret_keeps_a_focus_anchor_the_frontend_sent(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=[str(SHOPS)], text="One row for each shop we trade from.", state="confirmed"
        )
    )

    result = await interpret.build(deps)(
        _turn(message="One row per shop.", focus_anchor=str(SHOPS))
    )

    assert result["focus_anchor"] == str(SHOPS)


async def test_interpret_ignores_a_focus_anchor_it_cannot_read(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=[str(SHOPS)], text="One row for each shop we trade from.", state="confirmed"
        )
    )

    result = await interpret.build(deps)(_turn(message="One row per shop.", focus_anchor="!!!"))

    assert result["proposal"] is not None


async def test_interpret_can_add_a_line_about_the_workbook_itself(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=["overall.scope"],
            text="This covers the take-home range only, not on-trade.",
            state="confirmed",
        )
    )

    result = await interpret.build(deps)(_turn(message="It is take-home only."))

    assert result["proposal"] is not None


async def test_interpret_can_add_a_line_about_an_existing_link(
    deps: TurnDeps, llm: FakeLLM
) -> None:
    llm.queue(
        Interpretation(
            anchors=["rel.sales_to_products.rule"],
            text="Match on the first eight characters when the code has a suffix.",
            state="confirmed",
        )
    )

    result = await interpret.build(deps)(_turn(message="Match on the first eight."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.deltas[0].after is not None
    # A rule hanging off a link is still a rule — the facet decides, not what it is on.
    assert proposal.change.deltas[0].after.kind is NoteKind.RULE


async def test_interpret_ignores_a_kind_it_cannot_read(deps: TurnDeps, llm: FakeLLM) -> None:
    """A made-up kind falls back to what the anchor's facet implies."""
    llm.queue(
        Interpretation(
            anchors=["weekly_sales.exclusions"],
            text="Staff purchases are left out.",
            state="confirmed",
            kind="not-a-real-kind",
        )
    )

    result = await interpret.build(deps)(_turn(message="Staff purchases are out."))

    proposal = result["proposal"]
    assert proposal is not None
    assert proposal.change.deltas[0].after is not None
    assert proposal.change.deltas[0].after.kind is NoteKind.EXCLUSION

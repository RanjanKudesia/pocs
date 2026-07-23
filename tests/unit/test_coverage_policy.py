"""The agenda is decided by code: what to seed, what to ask next, when to stop."""

from __future__ import annotations

import pytest

from interview_agent.core.coverage_policy import (
    can_finish,
    coverage,
    dependents,
    enqueue,
    mark_answered,
    mark_deferred,
    next_question,
    open_items,
    score,
    seed_questions,
)
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import NoteState
from interview_agent.domain.questions import Question, QuestionKind, QuestionState
from interview_agent.domain.session import SessionState
from interview_agent.errors import DomainError

SUMMARY = Anchor.parse("summary.meaning")
WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")
SALES_TO_SHOPS = Anchor.parse("rel.sales_to_shops.status")
TARGETS_TO_PRODUCTS = Anchor.parse("rel.targets_to_products.status")
PROMOTIONS_TO_SALES = Anchor.parse("rel.promotions_to_sales.status")


@pytest.fixture
def seeded(beverages_state: SessionState, checks: DataChecks) -> SessionState:
    """The fixture state with the agenda the session would start from."""
    return beverages_state.model_copy(update={"questions": seed_questions(beverages_state, checks)})


def _anchors(state: SessionState) -> set[str]:
    return {str(question.anchor) for question in state.questions}


def _with(state: SessionState, updated: Question | None) -> SessionState:
    """The state with one question replaced, as the commit engine would leave it."""
    assert updated is not None

    return state.model_copy(
        update={
            "questions": tuple(
                updated if question.question_id == updated.question_id else question
                for question in state.questions
            )
        }
    )


# --- seeding --------------------------------------------------------------------


def test_seed_creates_question_for_every_open_note(seeded: SessionState) -> None:
    open_anchors = {str(note.anchor) for note in seeded.notes if note.state is NoteState.OPEN}

    assert open_anchors
    assert open_anchors <= _anchors(seeded)


def test_seed_creates_question_for_graph_data_mismatch(seeded: SessionState) -> None:
    question = seeded.question(f"q:{SALES_TO_PRODUCTS}")

    assert question is not None
    assert question.kind is QuestionKind.CONTRADICTION
    assert question.evidence is not None
    assert question.evidence.metrics["missing_values"] == 47
    assert "47" in question.prompt_seed


def test_seed_creates_no_question_for_fully_confirmed_link(seeded: SessionState) -> None:
    assert seeded.question(f"q:{SALES_TO_SHOPS}") is None
    assert seeded.question(f"q:{TARGETS_TO_PRODUCTS}") is None


def test_seed_still_asks_about_a_link_with_no_shared_column(seeded: SessionState) -> None:
    question = seeded.question(f"q:{PROMOTIONS_TO_SALES}")

    assert question is not None
    assert question.kind is QuestionKind.RELATIONSHIP


def test_seed_creates_no_question_for_a_confirmed_note(
    beverages_state: SessionState, checks: DataChecks
) -> None:
    note = beverages_state.note_for(WEEKLY_SALES)
    assert note is not None
    settled = beverages_state.model_copy(
        update={
            "notes": tuple(
                note.with_state(NoteState.CONFIRMED) if n.anchor == WEEKLY_SALES else n
                for n in beverages_state.notes
            )
        }
    )

    questions = seed_questions(settled, checks)

    assert all(question.anchor != WEEKLY_SALES for question in questions)


def test_seed_is_deterministic(beverages_state: SessionState, checks: DataChecks) -> None:
    runs = [seed_questions(beverages_state, checks) for _ in range(10)]

    assert all(run == runs[0] for run in runs)


def test_seed_without_data_checks_asks_about_every_unsettled_line(
    beverages_state: SessionState,
) -> None:
    questions = seed_questions(beverages_state)

    assert len(questions) == len(beverages_state.notes)


def test_seed_seeds_a_prompt_for_every_question(seeded: SessionState) -> None:
    for question in seeded.questions:
        assert question.prompt_seed.strip()
        assert question.prompt_seed.endswith(("?", ".", "”"))


# --- priority -------------------------------------------------------------------


def test_higher_dependency_question_ranks_first(seeded: SessionState) -> None:
    """Weekly Sales is touched by three links; Promotions by one."""
    weekly = seeded.question(f"q:{WEEKLY_SALES}")
    promotions = seeded.question("q:promotions.meaning")

    assert weekly is not None
    assert promotions is not None
    assert weekly.priority > promotions.priority
    assert open_items(seeded).index(weekly) < open_items(seeded).index(promotions)


def test_dependents_counts_the_links_that_touch_a_table(seeded: SessionState) -> None:
    assert dependents(WEEKLY_SALES, seeded) == 3
    assert dependents(Anchor.parse("promotions.meaning"), seeded) == 1
    assert dependents(SALES_TO_PRODUCTS, seeded) == 0
    assert dependents(Anchor.parse("overall.purpose"), seeded) == 6


def test_score_is_base_plus_dependency_weight(seeded: SessionState) -> None:
    question = seeded.question(f"q:{WEEKLY_SALES}")
    assert question is not None

    assert score(question, seeded) == 100 + 10 * 3


def test_a_meaning_outranks_a_relationship_detail_on_the_same_table(
    seeded: SessionState,
) -> None:
    meaning = seeded.question("q:promotions.meaning")
    detail = seeded.question(f"q:{PROMOTIONS_TO_SALES}")

    assert meaning is not None
    assert detail is not None
    assert meaning.priority > detail.priority


# --- ordering -------------------------------------------------------------------


def test_next_question_is_deterministic(seeded: SessionState) -> None:
    chosen = {next_question(seeded) for _ in range(10)}

    assert len(chosen) == 1


def test_next_question_prefers_blocking_work(seeded: SessionState) -> None:
    chosen = next_question(seeded)

    assert chosen is not None
    assert chosen.blocking


def test_next_question_is_none_when_the_agenda_is_empty(
    beverages_state: SessionState,
) -> None:
    assert next_question(beverages_state.model_copy(update={"questions": ()})) is None


def test_open_items_excludes_everything_settled(seeded: SessionState) -> None:
    first = next_question(seeded)
    assert first is not None
    after = seeded.model_copy(
        update={
            "questions": tuple(
                question.answered() if question.question_id == first.question_id else question
                for question in seeded.questions
            )
        }
    )

    assert first not in open_items(after)
    assert len(open_items(after)) == len(open_items(seeded)) - 1


# --- answering, deferring, enqueuing --------------------------------------------


def test_answering_question_marks_it_answered_and_advances(seeded: SessionState) -> None:
    first = next_question(seeded)
    assert first is not None

    delta = mark_answered(seeded, first.question_id)
    after = _with(seeded, delta.after)

    assert delta.after is not None
    assert delta.after.state is QuestionState.ANSWERED
    assert next_question(after) != first


def test_deferring_requires_reason(seeded: SessionState) -> None:
    first = next_question(seeded)
    assert first is not None

    with pytest.raises(DomainError):
        mark_deferred(seeded, first.question_id, "   ")


def test_deferred_question_excluded_from_next_but_present_in_coverage(
    seeded: SessionState,
) -> None:
    first = next_question(seeded)
    assert first is not None
    after = _with(seeded, mark_deferred(seeded, first.question_id, "Priya is on leave.").after)

    assert next_question(after) != first
    assert coverage(after).blocking.deferred + coverage(after).non_blocking.deferred == 1
    assert after.question(first.question_id) is not None


def test_deferred_question_keeps_its_reason(seeded: SessionState) -> None:
    first = next_question(seeded)
    assert first is not None

    delta = mark_deferred(seeded, first.question_id, "Priya owns this; she is on leave.")

    assert delta.after is not None
    assert delta.after.deferred_reason == "Priya owns this; she is on leave."


def test_new_question_can_be_enqueued_midsession(seeded: SessionState) -> None:
    extra = Question(
        question_id="q:weekly_sales.exclusions",
        anchor=Anchor.parse("weekly_sales.exclusions"),
        kind=QuestionKind.EXCLUSION,
        prompt_seed="Are staff purchases counted in these sales?",
    )

    delta = enqueue(seeded, extra)

    assert delta.before is None
    assert delta.after is not None
    assert delta.after.priority == 40 + 10 * 3


def test_enqueueing_a_question_that_is_already_there_raises(seeded: SessionState) -> None:
    existing = seeded.questions[0]

    with pytest.raises(DomainError):
        enqueue(seeded, existing)


def test_answering_an_unknown_question_raises(seeded: SessionState) -> None:
    with pytest.raises(DomainError):
        mark_answered(seeded, "q:no.such_question")


def test_deferring_an_unknown_question_raises(seeded: SessionState) -> None:
    with pytest.raises(DomainError):
        mark_deferred(seeded, "q:no.such_question", "because")


# --- coverage -------------------------------------------------------------------


def test_coverage_counts_blocking_and_nonblocking_separately(seeded: SessionState) -> None:
    result = coverage(seeded)

    assert result.blocking.total + result.non_blocking.total == len(seeded.questions)
    assert result.blocking.total > 0
    assert result.non_blocking.total > 0


def test_can_finish_false_while_blocking_open(seeded: SessionState) -> None:
    assert can_finish(seeded) is False


def test_can_finish_true_when_blocking_complete_with_nonblocking_open(
    seeded: SessionState,
) -> None:
    settled = seeded.model_copy(
        update={
            "questions": tuple(
                question.answered() if question.blocking else question
                for question in seeded.questions
            )
        }
    )

    assert can_finish(settled) is True
    assert coverage(settled).non_blocking.open > 0


def test_a_deferred_blocking_question_still_lets_the_session_finish(
    seeded: SessionState,
) -> None:
    settled = seeded.model_copy(
        update={
            "questions": tuple(
                question.deferred("Coming back to this next time.")
                if question.blocking
                else question
                for question in seeded.questions
            )
        }
    )

    assert can_finish(settled) is True
    assert coverage(settled).blocking.deferred > 0


@pytest.mark.parametrize(
    ("answered", "expected"),
    [(0, 0.0), (1, 50.0), (2, 100.0)],
)
def test_coverage_percentage_boundaries(
    seeded: SessionState, answered: int, expected: float
) -> None:
    two = seeded.questions[:2]
    state = seeded.model_copy(
        update={
            "questions": tuple(
                question.answered() if index < answered else question
                for index, question in enumerate(two)
            )
        }
    )

    counts = coverage(state)
    total = counts.blocking.total + counts.non_blocking.total
    resolved = counts.blocking.resolved + counts.non_blocking.resolved

    assert total == 2
    assert round(resolved / total * 100, 1) == expected


def test_coverage_of_an_empty_agenda_is_complete(beverages_state: SessionState) -> None:
    empty = beverages_state.model_copy(update={"questions": ()})

    result = coverage(empty)

    assert result.blocking.total == 0
    assert result.blocking.percent_complete == 100.0
    assert can_finish(empty) is True


def test_percent_complete_reports_progress_through_the_agenda(seeded: SessionState) -> None:
    counts = coverage(seeded).blocking
    assert counts.percent_complete == 0.0

    settled = _with(seeded, next_question(seeded).answered())  # type: ignore[union-attr]
    after = coverage(settled).blocking

    assert 0.0 < after.percent_complete < 100.0
    assert after.resolved == 1


def test_a_link_the_outline_has_forgotten_is_still_asked_about(
    beverages_state: SessionState, checks: DataChecks
) -> None:
    orphaned = beverages_state.model_copy(
        update={"outline": beverages_state.outline.model_copy(update={"relationships": ()})}
    )

    questions = seed_questions(orphaned, checks)

    assert any(question.anchor == SALES_TO_PRODUCTS for question in questions)


def test_an_undescribed_link_the_data_confirms_is_still_asked_about(
    beverages_state: SessionState, checks: DataChecks
) -> None:
    """The data proves the link exists; nobody has said what it means, so we ask."""
    undescribed = beverages_state.model_copy(
        update={
            "notes": tuple(
                note.model_copy(update={"state": NoteState.OPEN, "text": ""})
                if note.anchor == SALES_TO_SHOPS
                else note
                for note in beverages_state.notes
            )
        }
    )

    questions = seed_questions(undescribed, checks)
    asked = next(q for q in questions if q.anchor == SALES_TO_SHOPS)

    assert asked.kind is QuestionKind.RELATIONSHIP
    assert "belong together" in asked.prompt_seed

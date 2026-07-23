"""The agenda is session state, so it moves through the one commit path like everything else."""

from __future__ import annotations

import pytest

from interview_agent.core.commit import CommitEngine
from interview_agent.core.coverage_policy import (
    can_finish,
    coverage,
    enqueue,
    mark_answered,
    mark_deferred,
    next_question,
    seed_questions,
)
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.domain.questions import Question, QuestionKind, QuestionState
from interview_agent.domain.session import Session, SessionState
from interview_agent.errors import UnscopedChangeError
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import confirm
from tests.fakes.fake_clock import FakeClock


@pytest.fixture
def agenda(
    session: Session, beverages_state: SessionState, checks: DataChecks, clock: FakeClock
) -> tuple[WorkingCopy, CommitEngine]:
    seeded = beverages_state.model_copy(
        update={"questions": seed_questions(beverages_state, checks)}
    )
    copy = WorkingCopy(session, seeded)
    return copy, CommitEngine(copy, clock)


def test_answering_a_question_and_confirming_its_line_is_one_change(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    question = next_question(copy.state)
    assert question is not None

    engine.commit(
        engine.draft(
            anchors=(question.anchor,),
            deltas=(confirm(copy.state, question.anchor),),
            question_deltas=(mark_answered(copy.state, question.question_id),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )

    answered = copy.state.question(question.question_id)
    assert answered is not None
    assert answered.state is QuestionState.ANSWERED
    assert next_question(copy.state) != question


def test_the_agenda_survives_a_fold_of_the_log(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    for _ in range(4):
        question = next_question(copy.state)
        assert question is not None
        engine.commit(
            engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_answered(copy.state, question.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )

    assert copy.log.fold(copy.initial_state) == copy.state


def test_undo_puts_a_question_back_on_the_agenda(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    question = next_question(copy.state)
    assert question is not None
    committed = engine.commit(
        engine.draft(
            anchors=(question.anchor,),
            question_deltas=(mark_answered(copy.state, question.question_id),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )

    engine.undo(committed.change.change_id, actor="alex.manager")

    assert next_question(copy.state) == question


def test_a_change_cannot_settle_a_question_on_a_line_it_did_not_name(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    """The scoping rule covers the agenda, not just the notes."""
    copy, engine = agenda
    question = next_question(copy.state)
    assert question is not None
    other = next(q for q in copy.state.questions if q.anchor != question.anchor)

    sneaky = engine.draft(
        anchors=(question.anchor,),
        question_deltas=(mark_answered(copy.state, other.question_id),),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    with pytest.raises(UnscopedChangeError):
        engine.commit(sneaky)
    assert len(copy.log) == 0


def test_a_question_enqueued_midsession_joins_the_agenda(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    anchor = Anchor.parse("weekly_sales.exclusions")
    extra = Question(
        question_id="q:weekly_sales.exclusions",
        anchor=anchor,
        kind=QuestionKind.EXCLUSION,
        prompt_seed="Are staff purchases counted in these sales?",
    )

    engine.commit(
        engine.draft(
            anchors=(anchor,),
            question_deltas=(enqueue(copy.state, extra),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )

    assert copy.state.question("q:weekly_sales.exclusions") is not None
    assert coverage(copy.state).non_blocking.total >= 1


def test_a_session_becomes_finishable_once_the_blocking_work_is_settled(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    assert can_finish(copy.state) is False

    while True:
        question = next((q for q in copy.state.questions if q.blocking and not q.resolved), None)
        if question is None:
            break
        engine.commit(
            engine.draft(
                anchors=(question.anchor,),
                question_deltas=(mark_answered(copy.state, question.question_id),),
                origin=ChangeOrigin.CHAT,
                actor="alex.manager",
            )
        )

    assert can_finish(copy.state) is True
    assert coverage(copy.state).non_blocking.open > 0


def test_a_deferred_question_carries_its_reason_into_the_log(
    agenda: tuple[WorkingCopy, CommitEngine],
) -> None:
    copy, engine = agenda
    question = next_question(copy.state)
    assert question is not None

    engine.commit(
        engine.draft(
            anchors=(question.anchor,),
            question_deltas=(
                mark_deferred(copy.state, question.question_id, "Priya owns this; ask her."),
            ),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
            reason="Set aside at the manager's request.",
        )
    )

    entry = copy.log.entries[0]
    assert entry.question_deltas[0].after is not None
    assert entry.question_deltas[0].after.deferred_reason == "Priya owns this; ask her."

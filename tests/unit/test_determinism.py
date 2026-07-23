"""Section 5's determinism requirement: identical input, identical output, ten runs."""

from __future__ import annotations

import json

import pytest

from interview_agent.core.card_builder import build_card
from interview_agent.core.coverage_policy import next_question, open_items, seed_questions
from interview_agent.core.renderer import render
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.session import SessionState
from tests.fakes.fake_clock import EPOCH

RUNS = 10


@pytest.fixture
def state(beverages_state: SessionState, checks: DataChecks) -> SessionState:
    return beverages_state.model_copy(update={"questions": seed_questions(beverages_state, checks)})


def test_the_renderer_produces_identical_output_every_time(state: SessionState) -> None:
    outputs = {
        json.dumps(render(state).model_dump(mode="json"), sort_keys=True) for _ in range(RUNS)
    }

    assert len(outputs) == 1


def test_question_ordering_is_identical_every_time(state: SessionState) -> None:
    orderings = {tuple(question.question_id for question in open_items(state)) for _ in range(RUNS)}

    assert len(orderings) == 1
    assert len({next_question(state) for _ in range(RUNS)}) == 1


def test_seeding_produces_the_same_agenda_every_time(
    beverages_state: SessionState, checks: DataChecks
) -> None:
    agendas = [seed_questions(beverages_state, checks) for _ in range(RUNS)]

    assert all(agenda == agendas[0] for agenda in agendas)


def test_the_card_builder_produces_identical_output_every_time(state: SessionState) -> None:
    outputs = {
        json.dumps(
            build_card(state, version=1, created_at=EPOCH).model_dump(mode="json"), sort_keys=True
        )
        for _ in range(RUNS)
    }

    assert len(outputs) == 1

"""The card: every confirmed meaning, every uncertainty, and no bulk data."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from interview_agent.core.card_builder import build_card, template_matches
from interview_agent.core.coverage_policy import mark_deferred, seed_questions
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import NoteState
from interview_agent.domain.session import SessionState
from tests.fakes.fake_clock import EPOCH

SIZE_CEILING_BYTES = 32_768
WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")


@pytest.fixture
def settled(agenda_state: SessionState) -> SessionState:
    """A session where the manager confirmed two lines and left the rest as they were."""
    confirmed = {WEEKLY_SALES, Anchor.parse("shops.meaning")}

    return agenda_state.model_copy(
        update={
            "notes": tuple(
                note.with_state(NoteState.CONFIRMED) if note.anchor in confirmed else note
                for note in agenda_state.notes
            )
        }
    )


def _card(state: SessionState, version: int = 1) -> object:
    return build_card(state, version=version, created_at=EPOCH)


def test_card_contains_every_confirmed_meaning(settled: SessionState) -> None:
    card = _card(settled)

    anchors = {meaning.anchor for meaning in card.settled_meanings()}
    assert anchors == {"weekly_sales.meaning", "shops.meaning"}
    for meaning in card.settled_meanings():
        assert meaning.text
        assert meaning.state == NoteState.CONFIRMED


def test_card_marks_unsure_and_open_items(settled: SessionState) -> None:
    card = _card(settled)

    unsettled = {meaning.anchor: meaning for meaning in card.unsettled_meanings()}
    assert unsettled["summary.meaning"].state == NoteState.OPEN
    assert unsettled["targets.meaning"].state == NoteState.UNSURE
    assert all(meaning.settled is False for meaning in unsettled.values())


def test_card_carries_every_line_not_only_the_agreed_ones(settled: SessionState) -> None:
    card = _card(settled)

    assert len(card.meanings) == len(settled.notes)


def test_card_records_a_question_set_aside_with_its_reason(
    agenda_state: SessionState,
) -> None:
    question = agenda_state.questions[0]
    delta = mark_deferred(agenda_state, question.question_id, "Priya owns this; ask her.")
    assert delta.after is not None
    state = agenda_state.model_copy(
        update={
            "questions": tuple(
                delta.after if q.question_id == question.question_id else q
                for q in agenda_state.questions
            )
        }
    )

    card = _card(state)

    assert len(card.open_items) == 1
    assert "Priya owns this" in card.open_items[0]


def test_card_contains_no_bulk_data(settled: SessionState) -> None:
    serialised = json.dumps(_card(settled).model_dump(mode="json"))

    assert len(serialised.encode("utf-8")) < SIZE_CEILING_BYTES
    assert "PRD-2291" not in serialised, "example values live behind a pointer, not in the card"
    assert '"rows"' not in serialised


def test_card_references_have_required_shape(settled: SessionState) -> None:
    card = _card(settled)

    assert card.references
    for reference in card.references:
        assert reference.ref_id
        assert reference.kind
        assert reference.pointer


def test_evidence_travels_as_a_pointer(settled: SessionState) -> None:
    card = _card(settled)
    meaning = next(m for m in card.meanings if m.anchor == str(SALES_TO_PRODUCTS))

    assert meaning.evidence_ref == f"evidence:{SALES_TO_PRODUCTS}"
    reference = next(r for r in card.references if r.ref_id == meaning.evidence_ref)
    assert reference.kind == "evidence"
    assert reference.pointer.startswith("evidence:beverages:")


def test_the_change_log_is_referenced_not_inlined(settled: SessionState) -> None:
    card = _card(settled)

    reference = next(r for r in card.references if r.kind == "change_log")
    assert reference.pointer == "session:beverages:v1:changes"


def test_card_first_version_is_v1(settled: SessionState) -> None:
    assert _card(settled, version=1).identity.version == 1


def test_card_identity_names_the_category(settled: SessionState) -> None:
    identity = _card(settled, version=4).identity

    assert identity.category_id == "beverages"
    assert identity.category_name == "Beverages"
    assert identity.version == 4
    assert identity.created_at == EPOCH


def test_card_is_deterministic_for_same_state(settled: SessionState) -> None:
    outputs = {
        json.dumps(_card(settled).model_dump(mode="json"), sort_keys=True) for _ in range(10)
    }

    assert len(outputs) == 1


def test_a_session_with_nothing_agreed_still_produces_a_card(
    beverages_state: SessionState, checks: DataChecks
) -> None:
    state = beverages_state.model_copy(
        update={"questions": seed_questions(beverages_state, checks)}
    )

    card = _card(state)

    assert card.settled_meanings() == ()
    assert len(card.unsettled_meanings()) == len(state.notes)


def test_the_builder_still_matches_the_shape_the_template_declares(repo_root: Path) -> None:
    """The template belongs to the team that reads the card. If it moves, we should know."""
    template = json.loads(
        (repo_root / "fixtures" / "model_card.template.json").read_text(encoding="utf-8")
    )

    assert template_matches(template)


def test_a_template_that_lost_a_section_is_reported(repo_root: Path) -> None:
    template = json.loads(
        (repo_root / "fixtures" / "model_card.template.json").read_text(encoding="utf-8")
    )
    del template["references"]

    assert template_matches(template) is False


def test_the_card_carries_every_section_the_template_declares(
    settled: SessionState, repo_root: Path
) -> None:
    template = json.loads(
        (repo_root / "fixtures" / "model_card.template.json").read_text(encoding="utf-8")
    )
    declared = {key for key in template if not key.startswith("_")}

    produced = set(_card(settled).model_dump(mode="json"))

    assert declared <= produced

"""Format checks: shape and type only, with nothing read from the workbook."""

from __future__ import annotations

import pytest

from interview_agent.core.validation.format import validate_note_format, validate_state_value
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import RelationshipOutline, SessionState

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")


def _note(
    anchor: Anchor,
    *,
    kind: NoteKind = NoteKind.GRAIN,
    state: NoteState = NoteState.CONFIRMED,
    text: str = "One row for every product sold in one shop in one week.",
) -> Note:
    return Note(
        anchor=anchor,
        kind=kind,
        state=state,
        text=text,
        provenance=Provenance.MANAGER,
    )


@pytest.mark.parametrize("kind", list(NoteKind))
def test_format_accepts_valid_note(beverages_state: SessionState, kind: NoteKind) -> None:
    anchor = SALES_TO_PRODUCTS if kind is NoteKind.RELATIONSHIP else WEEKLY_SALES

    result = validate_note_format(_note(anchor, kind=kind), beverages_state)

    assert result.passed


def test_format_rejects_empty_grain(beverages_state: SessionState) -> None:
    result = validate_note_format(_note(WEEKLY_SALES, text=""), beverages_state)

    assert not result.passed
    assert "nothing written" in result.message


def test_format_accepts_an_empty_open_line(beverages_state: SessionState) -> None:
    result = validate_note_format(
        _note(WEEKLY_SALES, state=NoteState.OPEN, text=""), beverages_state
    )

    assert result.passed


def test_format_rejects_a_statement_too_short_to_mean_anything(
    beverages_state: SessionState,
) -> None:
    result = validate_note_format(_note(WEEKLY_SALES, text="sales"), beverages_state)

    assert not result.passed
    assert "sentence" in result.message


def test_format_accepts_a_short_free_note(beverages_state: SessionState) -> None:
    result = validate_note_format(
        _note(WEEKLY_SALES, kind=NoteKind.FREE_NOTE, text="Ask Priya."), beverages_state
    )

    assert result.passed


def test_format_rejects_text_over_limit(beverages_state: SessionState) -> None:
    result = validate_note_format(
        _note(WEEKLY_SALES, text="x " * 400), beverages_state, max_text_length=100
    )

    assert not result.passed
    assert "100" in result.message


def test_format_rejects_unknown_relationship(beverages_state: SessionState) -> None:
    result = validate_note_format(
        _note(Anchor.parse("rel.invented_link.status"), kind=NoteKind.RELATIONSHIP),
        beverages_state,
    )

    assert not result.passed
    assert "invented_link" in result.message


def test_format_rejects_unknown_table_in_relationship(beverages_state: SessionState) -> None:
    outline = beverages_state.outline.model_copy(
        update={
            "relationships": (
                RelationshipOutline(
                    relationship_id="sales_to_ghosts",
                    name="Weekly Sales and Ghosts",
                    from_table="weekly_sales",
                    to_table="ghost_table",
                ),
            )
        }
    )
    state = beverages_state.model_copy(update={"outline": outline})

    result = validate_note_format(
        _note(Anchor.parse("rel.sales_to_ghosts.status"), kind=NoteKind.RELATIONSHIP), state
    )

    assert not result.passed
    assert "ghost_table" in result.message


@pytest.mark.parametrize("state", ["confirmed", "unsure", "open", "set_aside"])
def test_format_accepts_every_real_state_value(state: str) -> None:
    assert validate_state_value(state).passed


@pytest.mark.parametrize("state", ["", "CONFIRMED", "maybe", "done", "yes"])
def test_format_rejects_invalid_state_value(state: str) -> None:
    result = validate_state_value(state)

    assert not result.passed
    assert "confirmed" in result.message

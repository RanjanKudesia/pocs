"""SessionState lookups and the note copy helper."""

from __future__ import annotations

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import SessionState, WorkbookOutline

NOTE = Note(
    anchor=Anchor.table("shops", "meaning"),
    kind=NoteKind.GRAIN,
    state=NoteState.UNSURE,
    text="One row for each shop.",
    provenance=Provenance.INFERRED_GRAPH,
)

STATE = SessionState(
    category_id="beverages",
    category_name="Beverages",
    outline=WorkbookOutline(),
    notes=(NOTE,),
)


def test_note_for_returns_the_note_at_that_anchor() -> None:
    assert STATE.note_for(Anchor.parse("shops.meaning")) == NOTE


def test_note_for_returns_none_for_an_empty_anchor() -> None:
    assert STATE.note_for(Anchor.parse("weekly_sales.meaning")) is None


def test_has_anchor_reflects_what_is_recorded() -> None:
    assert STATE.has_anchor(Anchor.parse("shops.meaning"))
    assert not STATE.has_anchor(Anchor.parse("weekly_sales.meaning"))


def test_anchors_lists_every_note_in_order() -> None:
    assert STATE.anchors() == (NOTE.anchor,)


def test_with_state_returns_a_copy_and_leaves_the_original_alone() -> None:
    confirmed = NOTE.with_state(NoteState.CONFIRMED)

    assert confirmed.state is NoteState.CONFIRMED
    assert confirmed.text == NOTE.text
    assert NOTE.state is NoteState.UNSURE

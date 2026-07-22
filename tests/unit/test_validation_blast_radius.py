"""Blast radius: a large removal is allowed, but only once the manager has seen it."""

from __future__ import annotations

from interview_agent.core.validation.blast_radius import assess, check_blast_radius
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change, ChangeOrigin, NoteDelta
from interview_agent.domain.session import SessionState
from tests.conftest import edit_text
from tests.fakes.fake_clock import FakeClock

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SUMMARY = Anchor.parse("summary.meaning")


def _removal(state: SessionState, *anchors: Anchor) -> Change:
    return Change(
        change_id="c-1",
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
        created_at=FakeClock().now(),
        anchors=anchors,
        deltas=tuple(
            NoteDelta(anchor=anchor, before=state.note_for(anchor), after=None)
            for anchor in anchors
        ),
    )


def _edit(state: SessionState, anchor: Anchor) -> Change:
    return Change(
        change_id="c-1",
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
        created_at=FakeClock().now(),
        anchors=(anchor,),
        deltas=(edit_text(state, anchor, "A perfectly ordinary correction."),),
    )


def test_single_note_edit_is_below_threshold(beverages_state: SessionState) -> None:
    result = check_blast_radius(beverages_state, _edit(beverages_state, WEEKLY_SALES))

    assert result.passed
    assert "removes nothing" in result.message


def test_edit_reports_what_it_touches(beverages_state: SessionState) -> None:
    radius = assess(beverages_state, _edit(beverages_state, WEEKLY_SALES))

    assert radius.notes_changed == 1
    assert radius.notes_removed == 0
    assert radius.proportion_removed == 0.0
    assert radius.requires_confirmation is False


def test_clearing_a_whole_section_requires_confirmation(beverages_state: SessionState) -> None:
    result = check_blast_radius(beverages_state, _removal(beverages_state, SUMMARY))

    assert result.requires_confirmation
    assert "Summary" in result.message
    assert "1 line" in result.message


def test_deleting_majority_of_document_requires_confirmation(
    beverages_state: SessionState,
) -> None:
    everything = beverages_state.anchors()

    radius = assess(beverages_state, _removal(beverages_state, *everything))

    assert radius.requires_confirmation
    assert radius.notes_removed == len(everything)
    assert radius.proportion_removed == 1.0


def test_blast_radius_threshold_read_from_settings(beverages_state: SessionState) -> None:
    """The same change is fine under one threshold and needs confirming under another."""
    change = _removal(beverages_state, SUMMARY)

    lenient = assess(beverages_state, change, max_notes_removed=10, max_proportion=1.0)
    strict = assess(beverages_state, change, max_notes_removed=0, max_proportion=0.001)

    assert strict.requires_confirmation
    # Still confirmed under the lenient thresholds, because it empties a section.
    assert lenient.sections_cleared == ("Summary",)


def test_removals_below_both_thresholds_pass(beverages_state: SessionState) -> None:
    """Removing one of a table's two lines empties nothing, so it stays below threshold."""
    extra = Anchor.parse("weekly_sales.exclusions")
    note = beverages_state.notes[1].model_copy(update={"anchor": extra})
    state = beverages_state.model_copy(update={"notes": (*beverages_state.notes, note)})

    result = check_blast_radius(state, _removal(state, extra))

    assert result.passed
    assert "1 line" in result.message


def test_removing_a_line_that_is_not_there_counts_for_nothing(
    beverages_state: SessionState,
) -> None:
    absent = Anchor.parse("ghost_table.meaning")

    radius = assess(beverages_state, _removal(beverages_state, absent))

    assert radius.notes_removed == 0
    assert radius.requires_confirmation is False


def test_clearing_every_relationship_names_that_section(beverages_state: SessionState) -> None:
    links = tuple(anchor for anchor in beverages_state.anchors() if str(anchor).startswith("rel."))

    radius = assess(beverages_state, _removal(beverages_state, *links), max_notes_removed=99)

    assert "how the tables fit together" in radius.sections_cleared


def test_clearing_the_overall_section_names_it(beverages_state: SessionState) -> None:
    radius = assess(beverages_state, _removal(beverages_state, Anchor.parse("overall.purpose")))

    assert "about this workbook" in radius.sections_cleared


def test_assessing_an_empty_document_does_not_divide_by_zero(
    beverages_state: SessionState,
) -> None:
    empty = beverages_state.model_copy(update={"notes": ()})

    radius = assess(empty, _removal(empty, WEEKLY_SALES))

    assert radius.proportion_removed == 0.0
    assert radius.requires_confirmation is False

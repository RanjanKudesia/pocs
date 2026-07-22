"""The mapper turns the upstream graph into notes without ever confirming anything."""

from __future__ import annotations

import pytest

from interview_agent.core.graph_mapping import build_initial_state
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import NoteKind, NoteState, Provenance
from interview_agent.domain.session import SessionState
from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.graph_source import RawGraph

EXPECTED_TABLES = (
    "weekly_sales",
    "summary",
    "product_list",
    "shops",
    "targets",
    "promotions",
)


def _grain_notes(state: SessionState) -> list[Anchor]:
    return [note.anchor for note in state.notes if note.kind is NoteKind.GRAIN]


def test_mapper_produces_note_per_table_meaning(beverages_state: SessionState) -> None:
    anchors = _grain_notes(beverages_state)

    assert len(anchors) == len(EXPECTED_TABLES)
    assert {anchor.target for anchor in anchors} == set(EXPECTED_TABLES)
    assert {anchor.facet for anchor in anchors} == {"meaning"}


def test_mapper_never_produces_a_confirmed_note(beverages_state: SessionState) -> None:
    states = {note.state for note in beverages_state.notes}

    assert NoteState.CONFIRMED not in states
    assert states <= {NoteState.OPEN, NoteState.UNSURE}


def test_mapper_maps_confidence_to_state(beverages_state: SessionState) -> None:
    high_confidence = beverages_state.note_for(Anchor.parse("product_list.meaning"))
    no_meaning = beverages_state.note_for(Anchor.parse("summary.meaning"))
    barely_a_guess = beverages_state.note_for(Anchor.parse("rel.promotions_to_sales.status"))

    assert high_confidence is not None
    assert high_confidence.state is NoteState.UNSURE
    assert high_confidence.confidence == 0.93

    assert no_meaning is not None
    assert no_meaning.state is NoteState.OPEN
    assert no_meaning.text == ""

    assert barely_a_guess is not None
    assert barely_a_guess.state is NoteState.OPEN


def test_mapper_preserves_evidence(beverages_state: SessionState) -> None:
    note = beverages_state.note_for(Anchor.parse("rel.sales_to_products.status"))

    assert note is not None
    assert note.evidence is not None
    assert note.evidence.metrics["match_rate"] == 0.96
    assert note.evidence.metrics["unmatched_values"] == 47
    assert "96" in note.evidence.summary
    assert "47" in note.evidence.summary


def test_mapper_caps_examples_and_records_how_many_were_omitted(
    beverages_state: SessionState,
) -> None:
    note = beverages_state.note_for(Anchor.parse("rel.sales_to_products.status"))

    assert note is not None
    assert note.evidence is not None
    assert note.evidence.examples == ("PRD-2291", "PRD-2318", "PRD-2404", "PRD-2419", "PRD-2450")
    assert note.evidence.omitted_example_count == 42


def test_mapper_produces_note_per_relationship(beverages_state: SessionState) -> None:
    anchors = {
        note.anchor.target for note in beverages_state.notes if note.kind is NoteKind.RELATIONSHIP
    }

    assert anchors == {
        "sales_to_shops",
        "sales_to_products",
        "targets_to_products",
        "promotions_to_sales",
    }


def test_mapper_marks_everything_as_inferred(beverages_state: SessionState) -> None:
    assert {note.provenance for note in beverages_state.notes} == {Provenance.INFERRED_GRAPH}


def test_mapper_builds_outline_in_workbook_order(beverages_state: SessionState) -> None:
    outline = beverages_state.outline

    assert [sheet.sheet_id for sheet in outline.sheets] == ["sales", "reference", "planning"]
    assert outline.table_ids() == EXPECTED_TABLES
    assert outline.file_name == "Beverages_Planning_FY25.xlsx"


def test_mapper_orders_sheets_by_position_not_file_order(raw_graph: RawGraph) -> None:
    shuffled = dict(raw_graph)
    shuffled["sheets"] = list(reversed(list(raw_graph["sheets"])))

    state = build_initial_state("beverages", shuffled)

    assert [sheet.sheet_id for sheet in state.outline.sheets] == ["sales", "reference", "planning"]


def test_mapper_places_tables_missing_from_every_sheet(raw_graph: RawGraph) -> None:
    orphaned = dict(raw_graph)
    orphaned["sheets"] = [{**sheet, "tables": []} for sheet in raw_graph["sheets"]]

    state = build_initial_state("beverages", orphaned)

    assert state.outline.table_ids() == EXPECTED_TABLES
    assert state.outline.sheets[-1].sheet_id == "unplaced"


def test_mapper_ignores_unknown_upstream_fields(raw_graph: RawGraph) -> None:
    extended = dict(raw_graph)
    extended["some_new_upstream_field"] = {"we": "do not know about this"}

    state = build_initial_state("beverages", extended)

    assert len(state.notes) == len(build_initial_state("beverages", raw_graph).notes)


def test_mapper_rejects_a_graph_it_cannot_read(raw_graph: RawGraph) -> None:
    broken = dict(raw_graph)
    broken["tables"] = [{"name": "no id here"}]

    with pytest.raises(UpstreamArtifactError):
        build_initial_state("beverages", broken)


def test_mapper_carries_category_identity(beverages_state: SessionState) -> None:
    assert beverages_state.category_id == "beverages"
    assert beverages_state.category_name == "Beverages"


def test_mapper_ignores_a_sheet_entry_naming_a_table_that_does_not_exist(
    raw_graph: RawGraph,
) -> None:
    dangling = dict(raw_graph)
    dangling["sheets"] = [
        {**sheet, "tables": [*sheet["tables"], "table_that_was_removed"]}
        for sheet in raw_graph["sheets"]
    ]

    state = build_initial_state("beverages", dangling)

    assert state.outline.table_ids() == EXPECTED_TABLES


def test_mapper_drops_evidence_that_says_nothing(raw_graph: RawGraph) -> None:
    silent = dict(raw_graph)
    silent["relationships"] = [
        {**link, "evidence": {"summary": "", "metrics": {}, "examples": []}}
        for link in raw_graph["relationships"]
    ]

    state = build_initial_state("beverages", silent)

    assert all(note.evidence is None for note in state.notes if note.kind is NoteKind.RELATIONSHIP)


def test_mapper_opens_a_meaning_it_barely_believes(raw_graph: RawGraph) -> None:
    doubtful = dict(raw_graph)
    doubtful["tables"] = [
        {**table, "confidence": 0.1} if table["id"] == "targets" else table
        for table in raw_graph["tables"]
    ]

    state = build_initial_state("beverages", doubtful)
    note = state.note_for(Anchor.parse("targets.meaning"))

    assert note is not None
    assert note.text != ""
    assert note.state is NoteState.OPEN

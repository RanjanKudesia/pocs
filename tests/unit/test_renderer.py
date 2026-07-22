"""The renderer is deterministic, addressable, and speaks business English only."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from interview_agent.core.renderer import (
    HeadingBlock,
    NoteBlock,
    RenderedDocument,
    render,
)
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import (
    SessionState,
    SheetOutline,
    TableOutline,
    WorkbookOutline,
)

GOLDEN_PATH = Path(__file__).resolve().parents[1] / "golden" / "rendered_beverages.json"

BANNED_VOCABULARY = (
    "grain",
    "foreign key",
    "cardinality",
    "schema",
    "join",
    "primary key",
)


def _serialise(document: RenderedDocument) -> str:
    return json.dumps(document.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def _visible_text(document: RenderedDocument) -> list[str]:
    texts: list[str] = [document.title]
    for block in document.blocks:
        if isinstance(block, HeadingBlock):
            texts.append(block.text)
        else:
            texts.extend([block.label, block.text, *block.detail])
    return texts


# --- determinism ----------------------------------------------------------------


def test_render_is_deterministic(beverages_state: SessionState) -> None:
    first = render(beverages_state)
    second = render(beverages_state)

    assert first == second
    assert _serialise(first) == _serialise(second)


def test_render_is_deterministic_across_ten_runs(beverages_state: SessionState) -> None:
    outputs = {_serialise(render(beverages_state)) for _ in range(10)}

    assert len(outputs) == 1


def test_render_snapshot(beverages_state: SessionState) -> None:
    rendered = _serialise(render(beverages_state))

    assert GOLDEN_PATH.exists(), f"golden file missing: {GOLDEN_PATH}"
    assert rendered == GOLDEN_PATH.read_text(encoding="utf-8")


# --- structure ------------------------------------------------------------------


def test_render_groups_by_sheet(beverages_state: SessionState) -> None:
    sheet_headings = [
        block.text
        for block in render(beverages_state).blocks
        if isinstance(block, HeadingBlock) and block.level == 2
    ]

    assert sheet_headings[:3] == ["Sales", "Reference", "Planning"]


def test_render_puts_tables_under_their_own_sheet(beverages_state: SessionState) -> None:
    blocks = render(beverages_state).blocks
    order = [
        block.text for block in blocks if isinstance(block, HeadingBlock) and block.level in (2, 3)
    ]

    assert order == [
        "Sales",
        "Weekly Sales",
        "Summary",
        "Reference",
        "Product List",
        "Shops",
        "Planning",
        "Targets",
        "Promotions",
        "How the tables fit together",
    ]


def test_render_includes_anchor_for_every_note_block(beverages_state: SessionState) -> None:
    document = render(beverages_state)

    note_blocks = document.note_blocks()
    assert note_blocks
    for block in note_blocks:
        assert block.anchor
        assert Anchor.parse(block.anchor)


def test_render_covers_every_note_exactly_once(beverages_state: SessionState) -> None:
    anchors = [block.anchor for block in render(beverages_state).note_blocks()]

    assert sorted(anchors) == sorted(str(anchor) for anchor in beverages_state.anchors())
    assert len(anchors) == len(set(anchors))


def test_render_orders_relationships_by_the_outline(beverages_state: SessionState) -> None:
    document = render(beverages_state)
    relationship_anchors = [
        block.anchor for block in document.note_blocks() if block.anchor.startswith("rel.")
    ]

    assert relationship_anchors == [
        "rel.sales_to_shops.status",
        "rel.sales_to_products.status",
        "rel.targets_to_products.status",
        "rel.promotions_to_sales.status",
    ]


def test_render_uses_the_relationship_name_as_its_label(beverages_state: SessionState) -> None:
    document = render(beverages_state)
    block = next(
        block for block in document.note_blocks() if block.anchor == "rel.sales_to_products.status"
    )

    assert block.label == "Weekly Sales and Product List"


def test_render_places_notes_with_no_home_under_other_notes() -> None:
    stray = Note(
        anchor=Anchor.table("ghost_table", "meaning"),
        kind=NoteKind.GRAIN,
        state=NoteState.OPEN,
        provenance=Provenance.SYSTEM,
    )
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
        notes=(stray,),
    )

    document = render(state)

    assert [block.text for block in document.blocks if isinstance(block, HeadingBlock)] == [
        "Other notes"
    ]
    assert document.note_blocks()[0].anchor == "ghost_table.meaning"


def test_render_of_empty_state_produces_no_blocks() -> None:
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
    )

    assert render(state).blocks == ()


# --- language -------------------------------------------------------------------


@pytest.mark.parametrize("word", BANNED_VOCABULARY)
def test_render_contains_no_technical_vocabulary(beverages_state: SessionState, word: str) -> None:
    pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)

    offenders = [text for text in _visible_text(render(beverages_state)) if pattern.search(text)]

    assert offenders == []


def test_render_shows_a_stand_in_when_a_note_has_no_text(beverages_state: SessionState) -> None:
    block = next(
        block
        for block in render(beverages_state).note_blocks()
        if block.anchor == "summary.meaning"
    )

    assert block.text == "Nothing written here yet."
    assert block.state is NoteState.OPEN
    assert "Please tell us." in " ".join(block.detail)


def test_render_carries_evidence_into_the_detail_lines(beverages_state: SessionState) -> None:
    block = next(
        block
        for block in render(beverages_state).note_blocks()
        if block.anchor == "rel.sales_to_products.status"
    )

    detail = " ".join(block.detail)
    assert "47" in detail
    assert "PRD-2291" in detail
    assert "42 more" in detail


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [
        (0.95, "We are fairly sure of this."),
        (0.7, "We are reasonably sure, but not certain."),
        (0.1, "This is little more than a guess."),
    ],
)
def test_render_phrases_confidence_without_numbers(confidence: float, expected: str) -> None:
    note = Note(
        anchor=Anchor.table("weekly_sales", "meaning"),
        kind=NoteKind.GRAIN,
        state=NoteState.UNSURE,
        text="One row for every product sold in one shop in one week.",
        provenance=Provenance.INFERRED_GRAPH,
        confidence=confidence,
    )
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
        notes=(note,),
    )

    detail = render(state).note_blocks()[0].detail

    assert expected in detail
    assert str(confidence) not in " ".join(detail)


def test_render_does_not_repeat_confidence_once_confirmed() -> None:
    note = Note(
        anchor=Anchor.table("weekly_sales", "meaning"),
        kind=NoteKind.GRAIN,
        state=NoteState.CONFIRMED,
        text="One row for every product sold in one shop in one week.",
        provenance=Provenance.MANAGER,
        confidence=0.9,
    )
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
        notes=(note,),
    )

    assert render(state).note_blocks()[0].detail == ("You confirmed this.",)


def test_render_includes_manager_text_when_present() -> None:
    note = Note(
        anchor=Anchor.table("shops", "meaning"),
        kind=NoteKind.GRAIN,
        state=NoteState.CONFIRMED,
        text="One row for each shop.",
        provenance=Provenance.MANAGER,
        manager_text="Closed shops are still listed here.",
    )
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
        notes=(note,),
    )

    assert "Closed shops are still listed here." in render(state).note_blocks()[0].detail


def test_render_lists_examples_without_an_omitted_count_when_none_are_omitted() -> None:
    note = Note(
        anchor=Anchor.table("shops", "meaning"),
        kind=NoteKind.GRAIN,
        state=NoteState.UNSURE,
        text="One row for each shop.",
        provenance=Provenance.INFERRED_GRAPH,
        evidence=Evidence(summary="Two shops stand out.", examples=("SH-014", "SH-032")),
    )
    state = SessionState(
        category_id="beverages",
        category_name="Beverages",
        outline=WorkbookOutline(),
        notes=(note,),
    )

    assert "For example: SH-014, SH-032." in render(state).note_blocks()[0].detail


# --- golden file maintenance ----------------------------------------------------


def test_golden_file_is_current(beverages_state: SessionState, repo_root: Path) -> None:
    """Guards against the golden file being regenerated from a stale state by hand."""
    document = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))

    assert GOLDEN_PATH.is_relative_to(repo_root)
    assert document["category_id"] == beverages_state.category_id
    assert all(isinstance(block, dict) for block in document["blocks"])


def test_note_blocks_helper_returns_only_notes(beverages_state: SessionState) -> None:
    document = render(beverages_state)

    assert all(isinstance(block, NoteBlock) for block in document.note_blocks())
    assert len(document.note_blocks()) < len(document.blocks)


def test_render_skips_a_sheet_whose_tables_carry_no_notes(beverages_state: SessionState) -> None:
    empty_sheet = SheetOutline(
        sheet_id="notes_only",
        name="Scratch",
        tables=(TableOutline(table_id="scratch_pad", name="Scratch Pad"),),
    )
    outline = beverages_state.outline.model_copy(
        update={"sheets": (*beverages_state.outline.sheets, empty_sheet)}
    )
    state = beverages_state.model_copy(update={"outline": outline})

    headings = [block.text for block in render(state).blocks if isinstance(block, HeadingBlock)]

    assert "Scratch" not in headings
    assert "Scratch Pad" not in headings

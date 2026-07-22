"""Renders session state into readable note blocks. Deterministic, no LLM, ever.

The notes the manager reads are always generated from state by this fixed template.
Nothing a model produces is ever placed into them directly.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.domain.notes import Note, NoteKind, NoteState
from interview_agent.domain.session import SessionState

# --- the vocabulary shown to the manager ----------------------------------------
#
# Business language only. The words a data engineer would reach for — grain, keys,
# joins, cardinality, schemas — never appear here, and a test enforces it.

KIND_LABELS: dict[NoteKind, str] = {
    NoteKind.GRAIN: "What one row means",
    NoteKind.MEASURE_DEFINITION: "How this figure is worked out",
    NoteKind.EXCLUSION: "What is left out",
    NoteKind.RELATIONSHIP: "How these fit together",
    NoteKind.RULE: "A rule to follow",
    NoteKind.FREE_NOTE: "Note",
}

STATE_PROMPTS: dict[NoteState, str] = {
    NoteState.CONFIRMED: "You confirmed this.",
    NoteState.UNSURE: "This is our reading of it. Please confirm or correct it.",
    NoteState.OPEN: "We could not work this out. Please tell us.",
    NoteState.SET_ASIDE: "Set aside for now, to come back to.",
}

EMPTY_TEXT = "Nothing written here yet."

CONFIDENCE_PHRASES: tuple[tuple[float, str], ...] = (
    (0.85, "We are fairly sure of this."),
    (0.6, "We are reasonably sure, but not certain."),
    (0.0, "This is little more than a guess."),
)

OVERALL_HEADING = "About this workbook"
RELATIONSHIPS_HEADING = "How the tables fit together"
LEFTOVER_HEADING = "Other notes"


class BlockKind(StrEnum):
    """The two things a rendered document is made of."""

    HEADING = "heading"
    NOTE = "note"


class HeadingBlock(BaseModel, frozen=True):
    """A section title. Carries no anchor because there is nothing to edit."""

    kind: Literal[BlockKind.HEADING] = BlockKind.HEADING
    block_id: str
    level: int = Field(ge=1, le=3, description="1 overall, 2 sheet or section, 3 table.")
    text: str


class NoteBlock(BaseModel, frozen=True):
    """One editable line of the understanding, addressed by its anchor."""

    kind: Literal[BlockKind.NOTE] = BlockKind.NOTE
    block_id: str
    anchor: str
    note_kind: NoteKind
    state: NoteState
    label: str = Field(description="What this line is about, in business language.")
    text: str = Field(description="The statement itself, or a stand-in when empty.")
    detail: tuple[str, ...] = Field(
        default=(),
        description="Supporting sentences: the prompt, how sure we are, the evidence.",
    )


Block = Annotated[HeadingBlock | NoteBlock, Field(discriminator="kind")]


class RenderedDocument(BaseModel, frozen=True):
    """The notes pane, as structure. The frontend decides how it looks."""

    category_id: str
    title: str
    blocks: tuple[Block, ...] = ()

    def note_blocks(self) -> tuple[NoteBlock, ...]:
        """Just the editable blocks, in document order."""
        return tuple(block for block in self.blocks if isinstance(block, NoteBlock))


def render(state: SessionState) -> RenderedDocument:
    """Build the readable document for ``state``.

    Totally deterministic: the same state renders byte-identically every time.
    Grouped overall, then sheet by sheet and table by table, then the links between
    tables, and finally anything not otherwise placed.
    """
    blocks: list[Block] = []
    rendered: set[Anchor] = set()

    blocks.extend(_overall_section(state, rendered))
    blocks.extend(_sheet_sections(state, rendered))
    blocks.extend(_relationship_section(state, rendered))
    blocks.extend(_leftover_section(state, rendered))

    return RenderedDocument(
        category_id=state.category_id,
        title=f"What we understand about {state.category_name}",
        blocks=tuple(blocks),
    )


# --- sections -------------------------------------------------------------------


def _overall_section(state: SessionState, rendered: set[Anchor]) -> list[Block]:
    notes = _notes_where(state, lambda note: note.anchor.scope is AnchorScope.OVERALL)

    if not notes:
        return []

    blocks: list[Block] = [HeadingBlock(block_id="heading:overall", level=1, text=OVERALL_HEADING)]
    blocks.extend(_note_block(note, rendered) for note in notes)
    return blocks


def _sheet_sections(state: SessionState, rendered: set[Anchor]) -> list[Block]:
    blocks: list[Block] = []

    for sheet in state.outline.sheets:
        sheet_blocks: list[Block] = []

        for table in sheet.tables:
            notes = _notes_for_table(state, table.table_id)
            if not notes:
                continue
            sheet_blocks.append(
                HeadingBlock(
                    block_id=f"heading:table:{table.table_id}",
                    level=3,
                    text=table.name,
                )
            )
            sheet_blocks.extend(_note_block(note, rendered) for note in notes)

        if not sheet_blocks:
            continue

        blocks.append(
            HeadingBlock(block_id=f"heading:sheet:{sheet.sheet_id}", level=2, text=sheet.name)
        )
        blocks.extend(sheet_blocks)

    return blocks


def _relationship_section(state: SessionState, rendered: set[Anchor]) -> list[Block]:
    by_target = {
        note.anchor.target: note
        for note in state.notes
        if note.anchor.scope is AnchorScope.RELATIONSHIP
    }
    ordered = [
        by_target[link.relationship_id]
        for link in state.outline.relationships
        if link.relationship_id in by_target
    ]
    ordered.extend(
        note
        for note in state.notes
        if note.anchor.scope is AnchorScope.RELATIONSHIP and note not in ordered
    )
    if not ordered:
        return []

    names = {link.relationship_id: link.name for link in state.outline.relationships}
    blocks: list[Block] = [
        HeadingBlock(block_id="heading:relationships", level=2, text=RELATIONSHIPS_HEADING)
    ]
    for note in ordered:
        blocks.append(_note_block(note, rendered, label=names.get(note.anchor.target)))
    return blocks


def _leftover_section(state: SessionState, rendered: set[Anchor]) -> list[Block]:
    remaining = [note for note in state.notes if note.anchor not in rendered]
    if not remaining:
        return []

    blocks: list[Block] = [
        HeadingBlock(block_id="heading:leftover", level=2, text=LEFTOVER_HEADING)
    ]
    blocks.extend(_note_block(note, rendered) for note in remaining)
    return blocks


# --- blocks ---------------------------------------------------------------------


def _notes_where(state: SessionState, predicate: Callable[[Note], bool]) -> list[Note]:
    return [note for note in state.notes if predicate(note)]


def _notes_for_table(state: SessionState, table_id: str) -> list[Note]:
    return [
        note
        for note in state.notes
        if note.anchor.scope is AnchorScope.TABLE and note.anchor.target == table_id
    ]


def _note_block(note: Note, rendered: set[Anchor], *, label: str | None = None) -> NoteBlock:
    rendered.add(note.anchor)
    anchor = str(note.anchor)

    return NoteBlock(
        block_id=f"note:{anchor}",
        anchor=anchor,
        note_kind=note.kind,
        state=note.state,
        label=label or KIND_LABELS[note.kind],
        text=note.text or EMPTY_TEXT,
        detail=_detail_lines(note),
    )


def _detail_lines(note: Note) -> tuple[str, ...]:
    lines: list[str] = [STATE_PROMPTS[note.state]]

    if note.state is not NoteState.CONFIRMED and note.confidence is not None:
        lines.append(_confidence_phrase(note.confidence))

    if note.evidence is not None:
        lines.append(note.evidence.summary)
        if note.evidence.examples:
            lines.append(
                _examples_phrase(note.evidence.examples, note.evidence.omitted_example_count)
            )

    if note.manager_text:
        lines.append(note.manager_text)

    return tuple(lines)


def _confidence_phrase(confidence: float) -> str:
    for threshold, phrase in CONFIDENCE_PHRASES:
        if confidence >= threshold:
            return phrase
    # Unreachable: the final threshold is 0.0 and confidence is never negative.
    return CONFIDENCE_PHRASES[-1][1]  # pragma: no cover


def _examples_phrase(examples: tuple[str, ...], omitted: int) -> str:
    listed = ", ".join(examples)
    if omitted > 0:
        return f"For example: {listed}, and {omitted} more."
    return f"For example: {listed}."

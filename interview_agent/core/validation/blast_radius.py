"""Blast radius: how much of the document a change would take away.

A large removal is not forbidden — it needs the manager to say yes, having been
told plainly what would be lost.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from interview_agent.core.validation import ValidationResult, needs_confirmation, passed
from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.domain.changes import Change
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note
from interview_agent.domain.session import SessionState

DEFAULT_MAX_NOTES_REMOVED = 3
DEFAULT_MAX_PROPORTION = 0.25

RELATIONSHIPS_SECTION = "how the tables fit together"
OVERALL_SECTION = "about this workbook"


class BlastRadius(BaseModel, frozen=True):
    """What a change would remove, and whether that needs confirming."""

    notes_removed: int = 0
    notes_changed: int = 0
    sections_cleared: tuple[str, ...] = ()
    proportion_removed: float = Field(
        default=0.0, ge=0.0, le=1.0, description="Share of the document that would go."
    )
    requires_confirmation: bool = False


def assess(
    state: SessionState,
    change: Change,
    *,
    max_notes_removed: int = DEFAULT_MAX_NOTES_REMOVED,
    max_proportion: float = DEFAULT_MAX_PROPORTION,
) -> BlastRadius:
    """Measure what ``change`` would take out of ``state``."""
    existing = {note.anchor for note in state.notes}
    removed = [
        delta.anchor for delta in change.deltas if delta.after is None and delta.anchor in existing
    ]
    changed = [
        delta.anchor for delta in change.deltas if delta.after is not None and not delta.is_noop()
    ]

    total = len(state.notes)
    proportion = len(removed) / total if total else 0.0
    cleared = _sections_cleared(state, set(removed))

    return BlastRadius(
        notes_removed=len(removed),
        notes_changed=len(changed),
        sections_cleared=cleared,
        proportion_removed=round(proportion, 4),
        requires_confirmation=(
            len(removed) > max_notes_removed or proportion > max_proportion or bool(cleared)
        ),
    )


def check_blast_radius(
    state: SessionState,
    change: Change,
    *,
    max_notes_removed: int = DEFAULT_MAX_NOTES_REMOVED,
    max_proportion: float = DEFAULT_MAX_PROPORTION,
) -> ValidationResult:
    """Assess ``change`` and phrase the result for the manager."""
    radius = assess(
        state,
        change,
        max_notes_removed=max_notes_removed,
        max_proportion=max_proportion,
    )

    evidence = Evidence(
        summary=_sentence(radius),
        metrics={
            "notes_removed": float(radius.notes_removed),
            "notes_changed": float(radius.notes_changed),
            "proportion_removed": radius.proportion_removed,
        },
        examples=radius.sections_cleared,
    )

    if radius.requires_confirmation:
        return needs_confirmation(evidence.summary, evidence)
    return passed(evidence.summary, evidence)


def _sections_cleared(state: SessionState, removed: set[Anchor]) -> tuple[str, ...]:
    """Sections that would be left with nothing in them."""
    before = list(state.notes)
    after = [note for note in before if note.anchor not in removed]
    cleared: list[str] = []

    for sheet in state.outline.sheets:
        for table in sheet.tables:
            if _for_table(before, table.table_id) and not _for_table(after, table.table_id):
                cleared.append(table.name)

    for scope, name in (
        (AnchorScope.RELATIONSHIP, RELATIONSHIPS_SECTION),
        (AnchorScope.OVERALL, OVERALL_SECTION),
    ):
        if _in_scope(before, scope) and not _in_scope(after, scope):
            cleared.append(name)

    return tuple(cleared)


def _for_table(notes: list[Note], table_id: str) -> list[Note]:
    return [
        note
        for note in notes
        if note.anchor.scope is AnchorScope.TABLE and note.anchor.target == table_id
    ]


def _in_scope(notes: list[Note], scope: AnchorScope) -> list[Note]:
    return [note for note in notes if note.anchor.scope is scope]


def _sentence(radius: BlastRadius) -> str:
    if radius.notes_removed == 0:
        return (
            f"This changes {radius.notes_changed} "
            f"{'line' if radius.notes_changed == 1 else 'lines'} and removes nothing."
        )

    parts = [
        f"This would remove {radius.notes_removed} "
        f"{'line' if radius.notes_removed == 1 else 'lines'}, "
        f"{round(radius.proportion_removed * 100)} in every 100 of the notes"
    ]
    if radius.sections_cleared:
        parts.append("and would leave nothing under " + ", ".join(radius.sections_cleared))
    return " ".join(parts) + "."

"""Session state: the notes, plus the workbook outline they hang off."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import Note


class TableOutline(BaseModel, frozen=True):
    """One table's identity and display name. Structure only, no meaning."""

    table_id: str
    name: str


class SheetOutline(BaseModel, frozen=True):
    """One sheet and the tables on it, in workbook order."""

    sheet_id: str
    name: str
    tables: tuple[TableOutline, ...] = ()


class RelationshipOutline(BaseModel, frozen=True):
    """One inferred link between two tables. Structure only, no meaning."""

    relationship_id: str
    name: str
    from_table: str
    to_table: str


class WorkbookOutline(BaseModel, frozen=True):
    """The shape of the workbook: which sheets hold which tables, and what links them.

    Ordering here is the ordering the renderer follows, so it is part of the
    contract rather than an accident of iteration.
    """

    file_name: str | None = None
    sheets: tuple[SheetOutline, ...] = ()
    relationships: tuple[RelationshipOutline, ...] = ()

    def table_ids(self) -> tuple[str, ...]:
        """Every table id, in workbook order."""
        return tuple(table.table_id for sheet in self.sheets for table in sheet.tables)


class SessionState(BaseModel, frozen=True):
    """Everything the session currently understands about one category's workbook.

    Immutable by convention: from Phase 2 onward the commit engine is the only
    thing that produces a new one.
    """

    category_id: str
    category_name: str
    outline: WorkbookOutline
    notes: tuple[Note, ...] = Field(
        default=(),
        description="Ordered; the renderer groups them but never reorders within a group.",
    )

    def note_for(self, anchor: Anchor) -> Note | None:
        """Return the note at ``anchor``, or None if nothing is recorded there."""
        for note in self.notes:
            if note.anchor == anchor:
                return note
        return None

    def anchors(self) -> tuple[Anchor, ...]:
        """Every anchor currently carrying a note, in note order."""
        return tuple(note.anchor for note in self.notes)

    def has_anchor(self, anchor: Anchor) -> bool:
        """Whether anything is recorded at ``anchor``."""
        return self.note_for(anchor) is not None


class SessionStatus(StrEnum):
    """Where a session is in its one and only life.

    Sessions are never resumed: a session runs once, and only finishing mints a
    version of the model card.
    """

    ACTIVE = "active"
    COMPLETE = "complete"
    ABANDONED = "abandoned"


class Session(BaseModel, frozen=True):
    """The identity and lifecycle of one interview, separate from what it produced."""

    session_id: str
    category_id: str
    actor: str = Field(description="The category manager, taken from upstream identity.")
    status: SessionStatus = SessionStatus.ACTIVE
    started_at: datetime
    finished_at: datetime | None = None

    def finished(self, *, at: datetime, status: SessionStatus) -> Session:
        """Return a copy marked as no longer running."""
        return self.model_copy(update={"status": status, "finished_at": at})

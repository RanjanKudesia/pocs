"""Session state: the notes, plus the workbook outline they hang off."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.notes import Note
from interview_agent.domain.questions import Question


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
    """One inferred link between two tables. Structure only, no meaning.

    The columns are carried so the data checks can test the link without reaching
    back into the upstream graph.
    """

    relationship_id: str
    name: str
    from_table: str
    to_table: str
    from_column: str | None = None
    to_column: str | None = None

    @property
    def has_shared_column(self) -> bool:
        """Whether upstream found a column on both sides to compare."""
        return bool(self.from_column and self.to_column)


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
    questions: tuple[Question, ...] = Field(
        default=(),
        description="The agenda. State, not a fixed script: it may grow mid-session.",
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

    def note_for_str(self, anchor: str) -> Note | None:
        """Return the note at an anchor given as text, for callers holding wire values."""
        return self.note_for(Anchor.parse(anchor))

    def has_anchor(self, anchor: Anchor) -> bool:
        """Whether anything is recorded at ``anchor``."""
        return self.note_for(anchor) is not None

    def question(self, question_id: str) -> Question | None:
        """Return the question with that id, or None."""
        for question in self.questions:
            if question.question_id == question_id:
                return question
        return None

    def questions_for(self, anchor: Anchor) -> tuple[Question, ...]:
        """Every question hanging off one line, in agenda order."""
        return tuple(question for question in self.questions if question.anchor == anchor)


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

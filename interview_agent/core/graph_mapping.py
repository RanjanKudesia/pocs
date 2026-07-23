"""Maps the upstream relationship graph (JSON 2) into the domain model.

This is the isolation layer for JSON 2's real schema: it is the only module that
knows the shape upstream produces. Everything downstream sees notes and an outline.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import (
    RelationshipOutline,
    SessionState,
    SheetOutline,
    TableOutline,
    WorkbookOutline,
)
from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.graph_source import RawGraph

LOW_CONFIDENCE = 0.4
"""Below this, an inference is too weak to present even as a guess; it starts open."""

MEANING_FACET = "meaning"
STATUS_FACET = "status"
PURPOSE_FACET = "purpose"

UNPLACED_SHEET_ID = "unplaced"
UNPLACED_SHEET_NAME = "Other tables"


# --- the upstream shape, described only here ------------------------------------


class _Lenient(BaseModel):
    """Upstream may add fields at any time; unknown ones are ignored, not fatal."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class _RawCategory(_Lenient):
    id: str = ""
    name: str = ""


class _RawWorkbook(_Lenient):
    file_name: str | None = None
    inferred_purpose: str | None = None
    confidence: float | None = None


class _RawSheet(_Lenient):
    id: str
    name: str
    position: int = 0
    tables: tuple[str, ...] = ()


class _RawTable(_Lenient):
    id: str
    name: str
    inferred_meaning: str | None = None
    confidence: float | None = None


class _RawEvidence(_Lenient):
    summary: str = ""
    metrics: dict[str, float] = Field(default_factory=dict)
    examples: tuple[str, ...] = ()


class _RawRelationship(_Lenient):
    id: str
    name: str
    from_: dict[str, str | None] = Field(default_factory=dict, alias="from")
    to: dict[str, str | None] = Field(default_factory=dict)
    inferred_meaning: str | None = None
    confidence: float | None = None
    evidence: _RawEvidence | None = None


class _RawGraphDocument(_Lenient):
    category: _RawCategory = _RawCategory()
    workbook: _RawWorkbook = _RawWorkbook()
    sheets: tuple[_RawSheet, ...] = ()
    tables: tuple[_RawTable, ...] = ()
    relationships: tuple[_RawRelationship, ...] = ()


# --- mapping --------------------------------------------------------------------


def build_initial_state(category_id: str, raw: RawGraph) -> SessionState:
    """Turn the upstream graph into the session's starting understanding.

    Every note arrives ``open`` or ``unsure``. Nothing is ``confirmed`` — only a
    human can confirm a meaning.

    Raises:
        UpstreamArtifactError: if the graph does not have the shape we can read.
    """
    document = _parse(raw)
    outline = _build_outline(document)

    notes = (
        *_overall_notes(document),
        *_table_notes(document, outline),
        *_relationship_notes(document),
    )

    return SessionState(
        category_id=category_id,
        category_name=document.category.name or category_id,
        outline=outline,
        notes=notes,
    )


def _parse(raw: RawGraph) -> _RawGraphDocument:
    try:
        return _RawGraphDocument.model_validate(dict(raw))
    except ValidationError as exc:
        raise UpstreamArtifactError(
            "The relationship graph is not in a shape this service can read.",
            details={"errors": exc.error_count()},
        ) from exc


def _build_outline(document: _RawGraphDocument) -> WorkbookOutline:
    by_id = {table.id: table for table in document.tables}
    placed: set[str] = set()
    sheets: list[SheetOutline] = []

    for raw_sheet in sorted(document.sheets, key=lambda sheet: (sheet.position, sheet.id)):
        tables: list[TableOutline] = []
        for table_id in raw_sheet.tables:
            table = by_id.get(table_id)
            if table is None:
                continue
            placed.add(table_id)
            tables.append(TableOutline(table_id=table.id, name=table.name))
        sheets.append(
            SheetOutline(sheet_id=raw_sheet.id, name=raw_sheet.name, tables=tuple(tables))
        )

    orphans = tuple(
        TableOutline(table_id=table.id, name=table.name)
        for table in document.tables
        if table.id not in placed
    )
    if orphans:
        sheets.append(
            SheetOutline(sheet_id=UNPLACED_SHEET_ID, name=UNPLACED_SHEET_NAME, tables=orphans)
        )

    relationships = tuple(
        RelationshipOutline(
            relationship_id=relationship.id,
            name=relationship.name,
            from_table=str(relationship.from_.get("table") or ""),
            to_table=str(relationship.to.get("table") or ""),
            from_column=relationship.from_.get("column"),
            to_column=relationship.to.get("column"),
        )
        for relationship in document.relationships
    )

    return WorkbookOutline(
        file_name=document.workbook.file_name,
        sheets=tuple(sheets),
        relationships=relationships,
    )


def _overall_notes(document: _RawGraphDocument) -> tuple[Note, ...]:
    purpose = (document.workbook.inferred_purpose or "").strip()
    return (
        Note(
            anchor=Anchor.overall(PURPOSE_FACET),
            kind=NoteKind.FREE_NOTE,
            state=_state_for(purpose, document.workbook.confidence),
            text=purpose,
            provenance=Provenance.INFERRED_GRAPH,
            confidence=document.workbook.confidence,
        ),
    )


def _table_notes(document: _RawGraphDocument, outline: WorkbookOutline) -> tuple[Note, ...]:
    by_id = {table.id: table for table in document.tables}
    notes: list[Note] = []

    for table_id in outline.table_ids():
        table = by_id[table_id]
        meaning = (table.inferred_meaning or "").strip()
        notes.append(
            Note(
                anchor=Anchor.table(table_id, MEANING_FACET),
                kind=NoteKind.GRAIN,
                state=_state_for(meaning, table.confidence),
                text=meaning,
                provenance=Provenance.INFERRED_GRAPH,
                confidence=table.confidence,
            )
        )
    return tuple(notes)


def _relationship_notes(document: _RawGraphDocument) -> tuple[Note, ...]:
    return tuple(
        Note(
            anchor=Anchor.relationship(relationship.id, STATUS_FACET),
            kind=NoteKind.RELATIONSHIP,
            state=_state_for(
                (relationship.inferred_meaning or "").strip(), relationship.confidence
            ),
            text=(relationship.inferred_meaning or "").strip(),
            provenance=Provenance.INFERRED_GRAPH,
            confidence=relationship.confidence,
            evidence=_map_evidence(relationship.evidence),
        )
        for relationship in document.relationships
    )


def _state_for(text: str, confidence: float | None) -> NoteState:
    """Decide a starting state. Never ``CONFIRMED`` — that is a human's word alone."""
    if not text:
        return NoteState.OPEN
    if confidence is not None and confidence < LOW_CONFIDENCE:
        return NoteState.OPEN
    return NoteState.UNSURE


def _map_evidence(raw: _RawEvidence | None) -> Evidence | None:
    if raw is None or not raw.summary:
        return None

    unmatched = int(raw.metrics.get("unmatched_values", 0))
    omitted = max(unmatched - len(raw.examples), 0)

    return Evidence(
        summary=raw.summary,
        metrics=dict(raw.metrics),
        examples=raw.examples,
        omitted_example_count=omitted,
    )


# --- mapping back ----------------------------------------------------------------
#
# The other direction: where in the upstream graph a line of our notes came from. This
# lives here for the same reason the forward mapping does — it is the only knowledge of
# JSON 2's shape, and it belongs in one file.

UPSTREAM_PATHS: dict[tuple[AnchorScope, str], str] = {
    (AnchorScope.OVERALL, PURPOSE_FACET): "workbook.inferred_purpose",
    (AnchorScope.TABLE, MEANING_FACET): "tables[{target}].inferred_meaning",
    (AnchorScope.RELATIONSHIP, STATUS_FACET): "relationships[{target}].inferred_meaning",
}


def upstream_path(anchor: Anchor) -> str | None:
    """Where in the upstream graph this line came from, or None if it is ours alone.

    A line the manager added during the session has no upstream origin, and saying so
    is more useful than inventing a path for it.
    """
    template = UPSTREAM_PATHS.get((anchor.scope, anchor.facet))
    return template.format(target=anchor.target) if template else None

"""Format checks: does a proposed value fit the kind of line it is going on?

Shape and type only. Nothing here reads the workbook.
"""

from __future__ import annotations

from interview_agent.core.validation import ValidationResult, failed, passed
from interview_agent.domain.anchors import AnchorScope
from interview_agent.domain.notes import Note, NoteKind, NoteState
from interview_agent.domain.session import SessionState

DEFAULT_MAX_TEXT_LENGTH = 600
MIN_SENTENCE_WORDS = 3

SENTENCE_KINDS = frozenset(
    {
        NoteKind.GRAIN,
        NoteKind.MEASURE_DEFINITION,
        NoteKind.EXCLUSION,
        NoteKind.RULE,
        NoteKind.RELATIONSHIP,
    }
)
"""Kinds that must read as a statement. A free note may be a fragment."""


def validate_note_format(
    note: Note,
    state: SessionState,
    *,
    max_text_length: int = DEFAULT_MAX_TEXT_LENGTH,
) -> ValidationResult:
    """Check that ``note`` is well-formed for its kind.

    An ``open`` line is allowed to be empty — that is what open means. Anything
    else must carry a statement of at least a few words.
    """
    checks = (
        _check_length(note, max_text_length),
        _check_statement(note),
        _check_relationship_endpoints(note, state),
    )

    for result in checks:
        if not result.passed:
            return result

    return passed("This reads as a well-formed line.")


def validate_state_value(raw: str) -> ValidationResult:
    """Check a state arriving as a bare string, before it becomes a ``NoteState``.

    The frontend and the model both send states as text; this is where an unknown
    one is caught with a readable message rather than a type error.
    """
    allowed = tuple(member.value for member in NoteState)

    if raw in allowed:
        return passed(f"'{raw}' is a state a line can be in.")

    return failed(
        f"'{raw}' is not something a line can be. It has to be one of: " + ", ".join(allowed) + "."
    )


def _check_length(note: Note, max_text_length: int) -> ValidationResult:
    if len(note.text) <= max_text_length:
        return passed("The wording is within length.")

    return failed(
        f"That is {len(note.text)} characters long, and a line can hold "
        f"{max_text_length}. Please shorten it.",
    )


def _check_statement(note: Note) -> ValidationResult:
    text = note.text.strip()

    if note.state is NoteState.OPEN and not text:
        return passed("An open line is allowed to be empty.")

    if not text:
        return failed("This line has nothing written on it.")

    if note.kind in SENTENCE_KINDS and len(text.split()) < MIN_SENTENCE_WORDS:
        return failed(f"'{text}' is too short to explain anything. Please write it as a sentence.")

    return passed("The wording reads as a statement.")


def _check_relationship_endpoints(note: Note, state: SessionState) -> ValidationResult:
    if note.anchor.scope is not AnchorScope.RELATIONSHIP:
        return passed("This line is not about a link between tables.")

    known = set(state.outline.table_ids())
    link = next(
        (
            candidate
            for candidate in state.outline.relationships
            if candidate.relationship_id == note.anchor.target
        ),
        None,
    )

    if link is None:
        return failed(
            f"We have no record of a link called '{note.anchor.target}' in this workbook."
        )

    unknown = sorted({link.from_table, link.to_table} - known)
    if unknown:
        return failed(
            "A link has to be between two tables we have: "
            + ", ".join(f"'{name}'" for name in unknown)
            + " is not one of them."
        )

    return passed("This link joins two tables we have.")

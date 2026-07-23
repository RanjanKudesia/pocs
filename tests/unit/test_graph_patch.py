"""The corrections a session made, in the upstream graph's own terms."""

from __future__ import annotations

import pytest

from interview_agent.core.commit import CommitEngine, Override
from interview_agent.core.graph_mapping import upstream_path
from interview_agent.core.graph_patch import build_patch
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta
from interview_agent.domain.evidence import Evidence
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import confirm, edit_text
from tests.fakes.fake_clock import EPOCH

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SHOPS = Anchor.parse("shops.meaning")
SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")
WORDING = "Each row is one product, in one shop, for one week."


def _patch(copy: WorkingCopy) -> object:
    return build_patch(copy.state, copy.log, session_id="sess-test", created_at=EPOCH)


def _edit(engine: CommitEngine, anchor: Anchor, text: str, actor: str = "alex.manager") -> None:
    engine.commit(
        engine.draft(
            anchors=(anchor,),
            deltas=(edit_text(engine.state, anchor, text),),
            origin=ChangeOrigin.CHAT,
            actor=actor,
            turn_id="t1",
        )
    )


# --- the mapping back ------------------------------------------------------------


@pytest.mark.parametrize(
    ("anchor", "path"),
    [
        ("weekly_sales.meaning", "tables[weekly_sales].inferred_meaning"),
        ("rel.sales_to_products.status", "relationships[sales_to_products].inferred_meaning"),
        ("overall.purpose", "workbook.inferred_purpose"),
    ],
)
def test_a_line_knows_where_it_came_from(anchor: str, path: str) -> None:
    assert upstream_path(Anchor.parse(anchor)) == path


def test_a_line_we_added_has_no_upstream_origin() -> None:
    assert upstream_path(Anchor.parse("weekly_sales.exclusions")) is None


# --- what the patch says ---------------------------------------------------------


def test_the_patch_records_what_was_inferred_and_what_was_agreed(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    before = working_copy.state.note_for(WEEKLY_SALES)
    assert before is not None

    _edit(engine, WEEKLY_SALES, WORDING)
    entry = _patch(working_copy).entries[0]

    assert entry.anchor == str(WEEKLY_SALES)
    assert entry.upstream_path == "tables[weekly_sales].inferred_meaning"
    assert entry.inferred == before.text
    assert entry.agreed == WORDING
    assert entry.decided_by == "alex.manager"
    assert entry.turn_id == "t1"
    assert entry.seq == 1


def test_the_patch_keeps_only_the_last_word_on_a_line(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    """A manager who corrects themselves produces one correction, not three."""
    original = working_copy.state.note_for(WEEKLY_SALES)
    assert original is not None

    _edit(engine, WEEKLY_SALES, "First attempt.")
    _edit(engine, WEEKLY_SALES, "Second attempt.")
    _edit(engine, WEEKLY_SALES, WORDING)

    entries = _patch(working_copy).entries
    assert len(entries) == 1
    assert entries[0].inferred == original.text, "still measured against what upstream guessed"
    assert entries[0].agreed == WORDING


def test_the_patch_ignores_what_the_system_did(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    """Seeding is ours, not a correction of anything."""
    engine.commit(
        engine.draft(
            anchors=(SHOPS,),
            deltas=(confirm(engine.state, SHOPS),),
            origin=ChangeOrigin.SYSTEM,
            actor="system",
        )
    )

    assert _patch(working_copy).entries == ()


def test_the_patch_carries_an_override_and_what_it_overrode(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    evidence = Evidence(summary="47 product codes are missing.", metrics={"missing_values": 47})

    engine.commit(
        engine.draft(
            anchors=(SALES_TO_PRODUCTS,),
            deltas=(confirm(engine.state, SALES_TO_PRODUCTS),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
            override=Override(reason="Those are discontinued lines.", evidence=evidence),
        )
    )

    entry = _patch(working_copy).entries[0]
    assert entry.reason == "Those are discontinued lines."
    assert entry.overrode_evidence == "47 product codes are missing."
    assert entry.state == NoteState.CONFIRMED


def test_corrections_are_separated_from_confirmations(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    """Confirming the guess is useful upstream too, but it is not a correction."""
    engine.commit(
        engine.draft(
            anchors=(SHOPS,),
            deltas=(confirm(engine.state, SHOPS),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )
    _edit(engine, WEEKLY_SALES, WORDING)

    patch = _patch(working_copy)
    assert len(patch.entries) == 2
    assert [entry.anchor for entry in patch.corrections()] == [str(WEEKLY_SALES)]


def test_a_line_the_manager_added_is_listed_as_an_addition(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    anchor = Anchor.parse("weekly_sales.exclusions")
    added = Note(
        anchor=anchor,
        kind=NoteKind.EXCLUSION,
        state=NoteState.CONFIRMED,
        text="Staff purchases are left out.",
        provenance=Provenance.MANAGER,
    )
    engine.commit(
        engine.draft(
            anchors=(anchor,),
            deltas=(NoteDelta(anchor=anchor, before=None, after=added),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
        )
    )

    patch = _patch(working_copy)
    addition = patch.additions()[0]

    assert addition.anchor == str(anchor)
    assert addition.upstream_path is None
    assert addition.inferred is None
    assert addition.agreed == "Staff purchases are left out."


def test_the_patch_names_the_session_it_came_from(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    _edit(engine, WEEKLY_SALES, WORDING)

    patch = _patch(working_copy)

    assert patch.category_id == "beverages"
    assert patch.session_id == "sess-test"
    assert patch.created_at == EPOCH


def test_the_patch_is_deterministic(working_copy: WorkingCopy, engine: CommitEngine) -> None:
    _edit(engine, WEEKLY_SALES, WORDING)
    _edit(engine, SHOPS, "One row per shop.")

    assert _patch(working_copy) == _patch(working_copy)
    assert [entry.anchor for entry in _patch(working_copy).entries] == [
        str(SHOPS),
        str(WEEKLY_SALES),
    ]

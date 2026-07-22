"""The commit engine: monotonic sequencing, strict scoping, and undo by inversion."""

from __future__ import annotations

import pytest

from interview_agent.core.commit import CommitEngine
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change, ChangeOrigin, NoteDelta, apply_change
from interview_agent.domain.notes import Note, NoteKind, NoteState, Provenance
from interview_agent.domain.session import SessionState
from interview_agent.errors import CommitError, UnscopedChangeError
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import confirm, edit_text
from tests.fakes.fake_clock import FakeClock

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
SHOPS = Anchor.parse("shops.meaning")
SUMMARY = Anchor.parse("summary.meaning")


def _edit(engine: CommitEngine, anchor: Anchor, text: str) -> Change:
    return engine.draft(
        anchors=(anchor,),
        deltas=(edit_text(engine.state, anchor, text),),
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
    )


# --- sequencing -----------------------------------------------------------------


def test_commit_assigns_monotonic_sequence(engine: CommitEngine) -> None:
    sequences = [engine.commit(_edit(engine, WEEKLY_SALES, f"Take {n}.")).seq for n in range(100)]

    assert sequences == list(range(1, 101))


def test_commit_appends_to_log(engine: CommitEngine, working_copy: WorkingCopy) -> None:
    first = engine.commit(_edit(engine, WEEKLY_SALES, "One row per product, shop and week."))
    engine.commit(_edit(engine, SHOPS, "One row per shop."))

    assert len(working_copy.log) == 2
    assert working_copy.log.entries[0] == first.change


def test_commit_applies_the_change_to_state(engine: CommitEngine) -> None:
    result = engine.commit(_edit(engine, WEEKLY_SALES, "One row per product, shop and week."))

    note = result.state.note_for(WEEKLY_SALES)
    assert note is not None
    assert note.text == "One row per product, shop and week."


def test_commit_refuses_a_change_that_already_has_a_sequence(engine: CommitEngine) -> None:
    committed = engine.commit(_edit(engine, WEEKLY_SALES, "First.")).change

    with pytest.raises(CommitError):
        engine.commit(committed)


def test_fold_equals_applied_state(engine: CommitEngine, working_copy: WorkingCopy) -> None:
    for index, anchor in enumerate([WEEKLY_SALES, SHOPS, SUMMARY, WEEKLY_SALES]):
        engine.commit(_edit(engine, anchor, f"Statement {index}."))

    folded = working_copy.log.fold(working_copy.initial_state)

    assert folded == working_copy.state


# --- scoping --------------------------------------------------------------------


def test_commit_rejects_unscoped_change(engine: CommitEngine, working_copy: WorkingCopy) -> None:
    before = working_copy.state
    sneaky = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(
            edit_text(before, WEEKLY_SALES, "A statement the manager asked for."),
            edit_text(before, SHOPS, "A statement nobody asked for."),
        ),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    with pytest.raises(UnscopedChangeError) as excinfo:
        engine.commit(sneaky)

    assert working_copy.state == before
    assert len(working_copy.log) == 0
    assert "shops.meaning" in str(excinfo.value.details["undeclared"])


def test_commit_rejects_a_change_whose_content_belongs_to_another_line(
    engine: CommitEngine,
) -> None:
    before = engine.state
    original = before.note_for(WEEKLY_SALES)
    assert original is not None

    smuggled = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(
            NoteDelta(
                anchor=WEEKLY_SALES,
                before=original,
                after=original.model_copy(update={"anchor": SHOPS}),
            ),
        ),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    with pytest.raises(CommitError):
        engine.commit(smuggled)


def test_the_llm_cannot_write_outside_what_the_manager_named(
    engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    """The single most important guarantee in the service: scoping beats the model."""
    before = working_copy.state
    proposal = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(
            edit_text(before, WEEKLY_SALES, "One row per product, shop and week."),
            confirm(before, SUMMARY),
        ),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    verdict = engine.propose(proposal)

    assert verdict.accepted is False
    with pytest.raises(UnscopedChangeError):
        engine.commit(proposal)
    assert working_copy.state == before


# --- proposals ------------------------------------------------------------------


def test_propose_accepts_a_clean_change_without_applying_it(
    engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    change = _edit(engine, WEEKLY_SALES, "One row per product, shop and week.")

    verdict = engine.propose(change)

    assert verdict.accepted is True
    assert verdict.problems == ()
    assert len(working_copy.log) == 0
    assert working_copy.dirty is False


def test_propose_reports_an_empty_change(engine: CommitEngine) -> None:
    empty = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    verdict = engine.propose(empty)

    assert verdict.accepted is False
    assert "would not alter anything" in verdict.problems[0]


def test_propose_reports_a_change_that_alters_nothing(engine: CommitEngine) -> None:
    note = engine.state.note_for(WEEKLY_SALES)
    assert note is not None
    unchanged = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(NoteDelta(anchor=WEEKLY_SALES, before=note, after=note),),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    verdict = engine.propose(unchanged)

    assert verdict.accepted is False


def test_propose_reports_a_delta_that_says_nothing(engine: CommitEngine) -> None:
    hollow = engine.draft(
        anchors=(WEEKLY_SALES,),
        deltas=(NoteDelta(anchor=WEEKLY_SALES),),
        origin=ChangeOrigin.CHAT,
        actor="agent",
    )

    verdict = engine.propose(hollow)

    assert verdict.accepted is False


# --- undo -----------------------------------------------------------------------


def test_undo_appends_inverse_not_deletion(engine: CommitEngine, working_copy: WorkingCopy) -> None:
    original_text = engine.state.note_for(WEEKLY_SALES)
    assert original_text is not None
    committed = engine.commit(_edit(engine, WEEKLY_SALES, "Something the manager regretted."))

    undone = engine.undo(committed.change.change_id, actor="alex.manager")

    assert len(working_copy.log) == 2
    assert working_copy.log.entries[0].change_id == committed.change.change_id
    assert undone.change.inverse_of == committed.change.change_id
    assert undone.state.note_for(WEEKLY_SALES) == original_text


def test_undo_of_undo_restores(engine: CommitEngine) -> None:
    committed = engine.commit(_edit(engine, WEEKLY_SALES, "The statement in question."))
    after_edit = engine.state

    undone = engine.undo(committed.change.change_id, actor="alex.manager")
    redone = engine.undo(undone.change.change_id, actor="alex.manager")

    assert redone.state == after_edit


def test_undo_consumes_a_sequence_number(engine: CommitEngine) -> None:
    committed = engine.commit(_edit(engine, WEEKLY_SALES, "First."))

    undone = engine.undo(committed.change.change_id, actor="alex.manager")

    assert undone.seq == committed.seq + 1


def test_undo_of_an_unknown_change_raises(engine: CommitEngine) -> None:
    with pytest.raises(CommitError):
        engine.undo("no-such-change", actor="alex.manager")


# --- adding and removing lines --------------------------------------------------


def test_commit_can_add_a_line_that_did_not_exist(engine: CommitEngine) -> None:
    anchor = Anchor.parse("weekly_sales.exclusions")
    added = Note(
        anchor=anchor,
        kind=NoteKind.EXCLUSION,
        state=NoteState.CONFIRMED,
        text="Staff purchases are left out.",
        provenance=Provenance.MANAGER,
    )
    change = engine.draft(
        anchors=(anchor,),
        deltas=(NoteDelta(anchor=anchor, before=None, after=added),),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
    )

    result = engine.commit(change)

    assert result.state.note_for(anchor) == added


def test_commit_can_remove_a_line(engine: CommitEngine) -> None:
    before = engine.state.note_for(SUMMARY)
    change = engine.draft(
        anchors=(SUMMARY,),
        deltas=(NoteDelta(anchor=SUMMARY, before=before, after=None),),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
        confirmed_by_manager=True,
    )

    result = engine.commit(change)

    assert result.state.note_for(SUMMARY) is None
    assert len(result.state.notes) == len(engine.state.notes)


def test_apply_change_preserves_note_order(beverages_state: SessionState) -> None:
    change = Change(
        change_id="c-1",
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
        created_at=FakeClock().now(),
        anchors=(SHOPS,),
        deltas=(edit_text(beverages_state, SHOPS, "One row per shop."),),
        seq=1,
    )

    after = apply_change(beverages_state, change)

    assert [note.anchor for note in after.notes] == [note.anchor for note in beverages_state.notes]


def test_apply_change_leaves_the_original_state_untouched(
    beverages_state: SessionState,
) -> None:
    change = Change(
        change_id="c-1",
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
        created_at=FakeClock().now(),
        anchors=(SHOPS,),
        deltas=(edit_text(beverages_state, SHOPS, "Rewritten."),),
        seq=1,
    )
    before = beverages_state.model_copy(deep=True)

    apply_change(beverages_state, change)

    assert beverages_state == before


def test_commit_refuses_a_change_that_reached_further_than_its_deltas(
    engine: CommitEngine, working_copy: WorkingCopy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence in depth: the result is compared to the declared scope, not just the intent.

    The declared-versus-delta check runs before applying. This one runs after, so a
    future bug in ``apply_change`` that cascaded into a neighbouring line would be
    refused rather than committed. Simulated here by making application misbehave.
    """
    before = working_copy.state

    def cascading_apply(state: SessionState, change: object) -> SessionState:  # noqa: ARG001
        notes = tuple(
            note.with_state(NoteState.CONFIRMED) if note.anchor == SHOPS else note
            for note in state.notes
        )
        return state.model_copy(update={"notes": notes})

    monkeypatch.setattr("interview_agent.core.commit.apply_change", cascading_apply)

    with pytest.raises(UnscopedChangeError) as excinfo:
        engine.commit(_edit(engine, WEEKLY_SALES, "A perfectly ordinary edit."))

    assert "shops.meaning" in str(excinfo.value.details["also_changed"])
    assert working_copy.state == before
    assert len(working_copy.log) == 0

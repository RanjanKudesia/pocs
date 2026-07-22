"""Validation reports; the commit engine decides. A manager can always override."""

from __future__ import annotations

import pytest

from interview_agent.core.commit import CommitEngine, Override
from interview_agent.core.renderer import render
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin, NoteDelta
from interview_agent.domain.notes import NoteState
from interview_agent.errors import ConfirmationRequiredError
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import confirm

SALES_TO_PRODUCTS = Anchor.parse("rel.sales_to_products.status")
SUMMARY = Anchor.parse("summary.meaning")


def test_commit_records_evidence_on_override(
    engine: CommitEngine, checks: DataChecks, working_copy: WorkingCopy
) -> None:
    """The manager says the link is fine; the data says 47 codes are missing. Both are kept."""
    verdict = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )
    assert not verdict.passed
    assert verdict.evidence is not None

    change = engine.draft(
        anchors=(SALES_TO_PRODUCTS,),
        deltas=(confirm(engine.state, SALES_TO_PRODUCTS),),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
        override=Override(
            reason="Those 47 are discontinued lines we still have sales history for.",
            evidence=verdict.evidence,
        ),
    )

    result = engine.commit(change)

    entry = working_copy.log.entries[0]
    assert entry.override_reason is not None
    assert "discontinued" in entry.override_reason
    assert entry.overridden_evidence is not None
    assert entry.overridden_evidence.metrics["missing_values"] == 47
    assert "PRD-2291" in entry.overridden_evidence.examples

    note = result.state.note_for(SALES_TO_PRODUCTS)
    assert note is not None
    assert note.state is NoteState.CONFIRMED


def test_the_change_log_explains_both_the_claim_and_what_it_contradicted(
    engine: CommitEngine, checks: DataChecks, working_copy: WorkingCopy
) -> None:
    verdict = checks.check_uniqueness("shops", "shop_code")

    engine.commit(
        engine.draft(
            anchors=(Anchor.parse("shops.meaning"),),
            deltas=(confirm(engine.state, Anchor.parse("shops.meaning")),),
            origin=ChangeOrigin.CHAT,
            actor="alex.manager",
            override=Override(
                reason="The three repeats are relocations; treat the newer row as current.",
                evidence=verdict.evidence,
            ),
        )
    )

    entry = working_copy.log.entries[0]
    assert entry.overridden_evidence is not None
    assert entry.overridden_evidence.examples == ("SH-014", "SH-032", "SH-088")


def test_commit_blocked_until_confirmation_for_high_blast_radius(
    engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    before = working_copy.state
    wipe = engine.draft(
        anchors=before.anchors(),
        deltas=tuple(
            NoteDelta(anchor=note.anchor, before=note, after=None) for note in before.notes
        ),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
    )

    with pytest.raises(ConfirmationRequiredError) as excinfo:
        engine.commit(wipe)

    assert "remove" in str(excinfo.value)
    assert working_copy.state == before
    assert len(working_copy.log) == 0


def test_the_same_change_commits_once_confirmed(
    engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    before = working_copy.state
    wipe = engine.draft(
        anchors=before.anchors(),
        deltas=tuple(
            NoteDelta(anchor=note.anchor, before=note, after=None) for note in before.notes
        ),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
        confirmed_by_manager=True,
    )

    result = engine.commit(wipe)

    assert result.state.notes == ()
    assert len(working_copy.log) == 1


def test_propose_reports_what_would_be_lost_without_refusing_it(engine: CommitEngine) -> None:
    removal = engine.draft(
        anchors=(SUMMARY,),
        deltas=(NoteDelta(anchor=SUMMARY, before=engine.state.note_for(SUMMARY), after=None),),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
    )

    verdict = engine.propose(removal)

    assert verdict.accepted is True
    assert verdict.requires_confirmation is True
    assert verdict.blast_radius is not None
    assert "Summary" in verdict.blast_radius.message


def test_an_ordinary_edit_needs_no_confirmation(engine: CommitEngine) -> None:
    anchor = Anchor.parse("weekly_sales.meaning")
    edit = engine.draft(
        anchors=(anchor,),
        deltas=(confirm(engine.state, anchor),),
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
    )

    verdict = engine.propose(edit)
    result = engine.commit(edit)

    assert verdict.requires_confirmation is False
    assert result.seq == 1


def test_undoing_a_confirmed_removal_needs_no_second_confirmation(
    engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    before = working_copy.state
    removal = engine.draft(
        anchors=(SUMMARY,),
        deltas=(NoteDelta(anchor=SUMMARY, before=before.note_for(SUMMARY), after=None),),
        origin=ChangeOrigin.CHAT,
        actor="alex.manager",
        confirmed_by_manager=True,
    )
    committed = engine.commit(removal)

    restored = engine.undo(committed.change.change_id, actor="alex.manager")

    # The line comes back at the end of the note list rather than where it sat, but
    # the renderer groups by table, so the document the manager reads is unchanged.
    by_anchor = sorted(restored.state.notes, key=lambda note: note.anchor.sort_key)
    assert by_anchor == sorted(before.notes, key=lambda note: note.anchor.sort_key)
    assert render(restored.state) == render(before)

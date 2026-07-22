"""The change log refuses anything that would break its ordering."""

from __future__ import annotations

import pytest

from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change, ChangeLog, ChangeOrigin, NoteDelta, apply_change
from interview_agent.domain.session import SessionState
from tests.conftest import edit_text
from tests.fakes.fake_clock import FakeClock

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")
ABSENT = Anchor.parse("never_existed.meaning")


def _change(state: SessionState, *, seq: int | None) -> Change:
    return Change(
        change_id=f"c-{seq}",
        origin=ChangeOrigin.DIRECT_EDIT,
        actor="alex.manager",
        created_at=FakeClock().now(),
        anchors=(WEEKLY_SALES,),
        deltas=(edit_text(state, WEEKLY_SALES, f"Version {seq}."),),
        seq=seq,
    )


def test_empty_log_reports_no_sequence(beverages_state: SessionState) -> None:
    log = ChangeLog()

    assert len(log) == 0
    assert log.last_seq == 0
    assert log.next_seq() == 1
    assert log.fold(beverages_state) == beverages_state


def test_append_rejects_a_change_with_no_sequence(beverages_state: SessionState) -> None:
    with pytest.raises(ValueError, match="sequence number"):
        ChangeLog().append(_change(beverages_state, seq=None))


def test_append_rejects_a_sequence_that_skips(beverages_state: SessionState) -> None:
    with pytest.raises(ValueError, match="increase by one"):
        ChangeLog().append(_change(beverages_state, seq=7))


def test_find_returns_none_for_an_unknown_id() -> None:
    assert ChangeLog().find("no-such-change") is None


def test_removing_a_line_that_is_not_there_changes_nothing(
    beverages_state: SessionState,
) -> None:
    removal = Change(
        change_id="c-1",
        origin=ChangeOrigin.SYSTEM,
        actor="system",
        created_at=FakeClock().now(),
        anchors=(ABSENT,),
        deltas=(NoteDelta(anchor=ABSENT, before=None, after=None),),
        seq=1,
    )

    assert apply_change(beverages_state, removal) == beverages_state


def test_delta_inverse_swaps_before_and_after(beverages_state: SessionState) -> None:
    delta = edit_text(beverages_state, WEEKLY_SALES, "Rewritten.")

    inverted = delta.inverse()

    assert inverted.before == delta.after
    assert inverted.after == delta.before
    assert inverted.inverse() == delta

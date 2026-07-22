"""The working copy tracks what is unsaved and round-trips through storage."""

from __future__ import annotations

import pytest

from interview_agent.core.commit import CommitEngine
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.domain.session import Session, SessionState, SessionStatus
from interview_agent.errors import StorageError
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import edit_text
from tests.fakes.fake_clock import FakeClock

WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")


def _commit(engine: CommitEngine, text: str) -> None:
    engine.commit(
        engine.draft(
            anchors=(WEEKLY_SALES,),
            deltas=(edit_text(engine.state, WEEKLY_SALES, text),),
            origin=ChangeOrigin.DIRECT_EDIT,
            actor="alex.manager",
        )
    )


def test_working_copy_starts_clean(working_copy: WorkingCopy) -> None:
    assert working_copy.dirty is False
    assert working_copy.last_saved_at is None
    assert len(working_copy.log) == 0


def test_working_copy_marks_dirty_on_commit(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    assert working_copy.dirty is False

    _commit(engine, "One row per product, shop and week.")

    assert working_copy.dirty is True


def test_mark_saved_clears_dirty(working_copy: WorkingCopy, engine: CommitEngine) -> None:
    _commit(engine, "One row per product, shop and week.")
    clock = FakeClock()

    working_copy.mark_saved(at=clock.now(), up_to_seq=working_copy.log.last_seq)

    assert working_copy.dirty is False
    assert working_copy.last_saved_at == clock.now()


def test_mark_saved_stays_dirty_when_a_change_landed_during_the_write(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    _commit(engine, "The version that was being written.")
    seq_being_written = working_copy.log.last_seq

    _commit(engine, "The version that arrived mid-write.")
    working_copy.mark_saved(at=FakeClock().now(), up_to_seq=seq_being_written)

    assert working_copy.dirty is True


def test_set_session_marks_dirty(working_copy: WorkingCopy) -> None:
    finished = working_copy.session.finished(at=FakeClock().now(), status=SessionStatus.COMPLETE)

    working_copy.set_session(finished)

    assert working_copy.session.status is SessionStatus.COMPLETE
    assert working_copy.dirty is True


def test_saved_document_roundtrips(working_copy: WorkingCopy, engine: CommitEngine) -> None:
    _commit(engine, "One row per product, shop and week.")
    _commit(engine, "Corrected once more.")
    working_copy.mark_saved(at=FakeClock().now(), up_to_seq=working_copy.log.last_seq)

    restored = WorkingCopy.from_document(working_copy.to_document())

    assert restored.state == working_copy.state
    assert restored.log.entries == working_copy.log.entries
    assert restored.session == working_copy.session
    assert restored.last_saved_at == working_copy.last_saved_at


def test_restored_copy_folds_its_log_rather_than_trusting_a_stored_state(
    working_copy: WorkingCopy, engine: CommitEngine
) -> None:
    _commit(engine, "One row per product, shop and week.")

    restored = WorkingCopy.from_document(working_copy.to_document())

    assert restored.state == restored.log.fold(restored.initial_state)


def test_restored_copy_starts_clean(working_copy: WorkingCopy, engine: CommitEngine) -> None:
    _commit(engine, "One row per product, shop and week.")

    restored = WorkingCopy.from_document(working_copy.to_document())

    assert restored.dirty is False


def test_from_document_rejects_something_that_is_not_a_working_copy() -> None:
    with pytest.raises(StorageError):
        WorkingCopy.from_document({"hello": "world"})


def test_from_document_rejects_a_different_document_version(
    working_copy: WorkingCopy,
) -> None:
    document = dict(working_copy.to_document())
    document["document_version"] = 99

    with pytest.raises(StorageError) as excinfo:
        WorkingCopy.from_document(document)

    assert excinfo.value.details["found"] == 99


def test_storage_key_is_derived_from_the_session_id(
    session: Session, beverages_state: SessionState
) -> None:
    assert WorkingCopy(session, beverages_state).storage_key() == "sessions/sess-test"

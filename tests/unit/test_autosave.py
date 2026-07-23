"""Autosave writes only when there is something to write, and never twice at once."""

from __future__ import annotations

import asyncio

import pytest

from interview_agent.core.commit import CommitEngine
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import ChangeOrigin
from interview_agent.session.autosave import AutosaveTask
from interview_agent.session.working_copy import WorkingCopy
from tests.conftest import edit_text
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_storage import FakeStorage

INTERVAL = 120.0
WEEKLY_SALES = Anchor.parse("weekly_sales.meaning")


@pytest.fixture
def autosave(working_copy: WorkingCopy, storage: FakeStorage, clock: FakeClock) -> AutosaveTask:
    return AutosaveTask(working_copy, storage, clock, interval_s=INTERVAL)


def _commit(engine: CommitEngine, text: str) -> None:
    engine.commit(
        engine.draft(
            anchors=(WEEKLY_SALES,),
            deltas=(edit_text(engine.state, WEEKLY_SALES, text),),
            origin=ChangeOrigin.DIRECT_EDIT,
            actor="alex.manager",
        )
    )


async def test_autosave_skips_when_clean(
    autosave: AutosaveTask, storage: FakeStorage, clock: FakeClock
) -> None:
    autosave.start()
    await clock.advance(0)

    await clock.advance(INTERVAL * 3)

    assert storage.save_count == 0
    await autosave.stop(final_save=False)


async def test_autosave_persists_when_dirty(
    autosave: AutosaveTask,
    engine: CommitEngine,
    working_copy: WorkingCopy,
    storage: FakeStorage,
    clock: FakeClock,
) -> None:
    autosave.start()
    await clock.advance(0)
    _commit(engine, "One row per product, shop and week.")

    await clock.advance(INTERVAL)

    assert storage.save_count == 1
    assert autosave.save_count == 1
    assert storage.save_calls == ["sessions/sess-test"]
    assert working_copy.dirty is False
    await autosave.stop(final_save=False)


async def test_autosave_writes_once_per_batch_of_changes(
    autosave: AutosaveTask, engine: CommitEngine, storage: FakeStorage, clock: FakeClock
) -> None:
    autosave.start()
    await clock.advance(0)
    _commit(engine, "First.")
    _commit(engine, "Second.")

    await clock.advance(INTERVAL)
    await clock.advance(INTERVAL)

    assert storage.save_count == 1
    await autosave.stop(final_save=False)


async def test_autosave_does_not_overlap(
    working_copy: WorkingCopy, engine: CommitEngine, clock: FakeClock
) -> None:
    slow_storage = FakeStorage(save_delay=0.05)
    autosave = AutosaveTask(working_copy, slow_storage, clock, interval_s=INTERVAL)
    autosave.start()
    await clock.advance(0)
    _commit(engine, "One row per product, shop and week.")

    await clock.advance(INTERVAL)
    await clock.advance(INTERVAL)
    await autosave.stop(final_save=False)

    assert slow_storage.max_concurrent_saves == 1
    assert slow_storage.save_count == 1


async def test_a_manual_save_cannot_join_one_already_in_flight(
    working_copy: WorkingCopy, engine: CommitEngine, clock: FakeClock
) -> None:
    slow_storage = FakeStorage(save_delay=0.05)
    autosave = AutosaveTask(working_copy, slow_storage, clock, interval_s=INTERVAL)
    _commit(engine, "One row per product, shop and week.")

    await asyncio.gather(autosave.save_now(), autosave.save_now())

    assert slow_storage.max_concurrent_saves == 1
    assert slow_storage.save_count == 2


async def test_stopping_mid_write_lets_the_write_finish(
    working_copy: WorkingCopy, engine: CommitEngine, clock: FakeClock
) -> None:
    slow_storage = FakeStorage(save_delay=0.05)
    autosave = AutosaveTask(working_copy, slow_storage, clock, interval_s=INTERVAL)
    autosave.start()
    await clock.advance(0)
    _commit(engine, "Committed just before shutdown.")

    await clock.advance(INTERVAL)
    await autosave.stop(final_save=False)

    assert slow_storage.save_count == 1
    assert working_copy.dirty is False


async def test_manual_save_persists_and_clears_dirty(
    autosave: AutosaveTask, engine: CommitEngine, working_copy: WorkingCopy, storage: FakeStorage
) -> None:
    _commit(engine, "One row per product, shop and week.")

    written = await autosave.save_if_dirty()

    assert written is True
    assert storage.save_count == 1
    assert working_copy.dirty is False


async def test_manual_save_of_a_clean_copy_writes_nothing(
    autosave: AutosaveTask, storage: FakeStorage
) -> None:
    written = await autosave.save_if_dirty()

    assert written is False
    assert storage.save_count == 0


async def test_save_now_writes_even_when_clean(
    autosave: AutosaveTask, storage: FakeStorage
) -> None:
    written = await autosave.save_now()

    assert written is True
    assert storage.save_count == 1


async def test_stop_forces_a_final_save_of_pending_work(
    autosave: AutosaveTask, engine: CommitEngine, storage: FakeStorage, clock: FakeClock
) -> None:
    autosave.start()
    await clock.advance(0)
    _commit(engine, "Written just before the socket closed.")

    await autosave.stop()

    assert storage.save_count == 1
    assert autosave.running is False


async def test_stop_can_skip_the_final_save(
    autosave: AutosaveTask, engine: CommitEngine, storage: FakeStorage
) -> None:
    _commit(engine, "Discarded.")

    await autosave.stop(final_save=False)

    assert storage.save_count == 0


async def test_starting_twice_runs_one_task(autosave: AutosaveTask, clock: FakeClock) -> None:
    autosave.start()
    await clock.advance(0)

    autosave.start()
    await clock.advance(0)

    assert clock.sleeper_count == 1
    await autosave.stop(final_save=False)


async def test_stop_before_start_is_harmless(autosave: AutosaveTask) -> None:
    await autosave.stop(final_save=False)

    assert autosave.running is False


async def test_a_failed_save_does_not_end_the_session(
    working_copy: WorkingCopy, engine: CommitEngine, clock: FakeClock
) -> None:
    storage = FakeStorage()
    storage.fail_next_save = True
    autosave = AutosaveTask(working_copy, storage, clock, interval_s=INTERVAL)
    autosave.start()
    await clock.advance(0)
    _commit(engine, "The write that failed.")

    await clock.advance(INTERVAL)
    assert autosave.running is True
    assert working_copy.dirty is True

    await clock.advance(INTERVAL)

    assert storage.save_count == 1
    assert working_copy.dirty is False
    await autosave.stop(final_save=False)


async def test_a_listener_is_told_when_a_save_lands(
    autosave: AutosaveTask, engine: CommitEngine
) -> None:
    told: list[tuple[object, int]] = []

    async def listener(at: object, seq: int) -> None:
        told.append((at, seq))

    autosave.listen(listener)
    _commit(engine, "One row per product, shop and week.")

    await autosave.save_if_dirty()

    assert [seq for _, seq in told] == [1]


async def test_a_listener_that_stops_listening_is_not_told(
    autosave: AutosaveTask, engine: CommitEngine
) -> None:
    told: list[int] = []

    async def listener(_at: object, seq: int) -> None:
        told.append(seq)

    autosave.listen(listener)
    autosave.stop_listening(listener)
    _commit(engine, "One row per product, shop and week.")

    await autosave.save_if_dirty()

    assert told == []


async def test_removing_a_listener_that_was_never_added_is_harmless(
    autosave: AutosaveTask,
) -> None:
    async def stranger(_at: object, _seq: int) -> None:
        raise AssertionError("never called")

    autosave.stop_listening(stranger)


async def test_a_failing_listener_does_not_fail_the_save(
    autosave: AutosaveTask, engine: CommitEngine, working_copy: WorkingCopy
) -> None:
    """A closed socket must not stop the work being written."""

    async def broken(_at: object, _seq: int) -> None:
        raise RuntimeError("the socket went away")

    autosave.listen(broken)
    _commit(engine, "One row per product, shop and week.")

    assert await autosave.save_if_dirty() is True
    assert working_copy.dirty is False

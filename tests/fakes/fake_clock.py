"""A clock the test drives. Nothing in the suite ever waits on real time."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

EPOCH = datetime(2026, 7, 23, 9, 0, 0, tzinfo=UTC)


class FakeClock:
    """Time moves only when a test says so.

    Sleepers register a deadline and block until :meth:`advance` carries the clock
    past it, so an autosave interval can elapse in a microsecond.
    """

    def __init__(self, start: datetime = EPOCH, *, auto_advance: bool = False) -> None:
        """Start the clock at ``start``.

        With ``auto_advance``, a sleep records itself and returns at once, moving the
        clock forward — what a backoff test wants, where the waiting is the subject
        rather than the schedule.
        """
        self._now = start
        self._auto_advance = auto_advance
        self._sleepers: list[tuple[datetime, asyncio.Event]] = []
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        """The current fake time."""
        return self._now

    async def sleep(self, seconds: float) -> None:
        """Block until the clock is advanced past ``seconds`` from now."""
        self.sleeps.append(seconds)

        if self._auto_advance:
            self._now += timedelta(seconds=seconds)
            return

        deadline = self._now + timedelta(seconds=seconds)
        event = asyncio.Event()
        self._sleepers.append((deadline, event))

        await event.wait()

    async def advance(self, seconds: float) -> None:
        """Move time forward and wake everything now due."""
        self._now += timedelta(seconds=seconds)

        due = [entry for entry in self._sleepers if entry[0] <= self._now]
        for entry in due:
            self._sleepers.remove(entry)
            entry[1].set()

        await _let_tasks_run()

    @property
    def sleeper_count(self) -> int:
        """How many callers are currently waiting."""
        return len(self._sleepers)


async def _let_tasks_run(turns: int = 5) -> None:
    """Yield the event loop enough times for woken tasks to reach their next await."""
    for _ in range(turns):
        await asyncio.sleep(0)

"""The periodic save: writes a dirty working copy, and nothing else."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import datetime

from interview_agent.errors import StorageError
from interview_agent.logging import get_logger
from interview_agent.ports.clock import ClockPort
from interview_agent.ports.storage import StoragePort
from interview_agent.session.working_copy import WorkingCopy

log = get_logger(__name__)

SaveListener = Callable[[datetime, int], Awaitable[None]]
"""Told when a save lands, with when it happened and what it covered."""


class AutosaveTask:
    """Persists a working copy every ``interval_s`` seconds, but only when dirty.

    One lock guards persistence, so a save that outlives its interval is never
    joined by a second. Cancellation is clean: a write in flight completes before
    the task stops.
    """

    def __init__(
        self,
        working_copy: WorkingCopy,
        storage: StoragePort,
        clock: ClockPort,
        *,
        interval_s: float,
    ) -> None:
        """Bind the task to one working copy. Nothing runs until :meth:`start`."""
        self._working_copy = working_copy
        self._storage = storage
        self._clock = clock
        self._interval_s = interval_s
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._save_count = 0
        self._listeners: list[SaveListener] = []

    @property
    def running(self) -> bool:
        """Whether the periodic task is currently scheduled."""
        return self._task is not None and not self._task.done()

    @property
    def save_count(self) -> int:
        """How many writes this task has actually performed."""
        return self._save_count

    def listen(self, listener: SaveListener) -> None:
        """Be told when a save lands, so an open socket can say so on screen."""
        self._listeners.append(listener)

    def stop_listening(self, listener: SaveListener) -> None:
        """Stop being told. Called when a socket closes."""
        with contextlib.suppress(ValueError):
            self._listeners.remove(listener)

    def start(self) -> None:
        """Begin saving on the interval. Calling twice is a no-op."""
        if self.running:
            return
        self._task = asyncio.create_task(self._run(), name="autosave")

    async def stop(self, *, final_save: bool = True) -> None:
        """Stop the task, optionally forcing one last save of pending work.

        Waits for any write already in flight, so shutdown cannot interrupt one
        mid-file.
        """
        task = self._task
        self._task = None

        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        # A write shielded from that cancellation may still be running. Taking the
        # lock waits for it, so shutdown can never cut a document in half.
        async with self._lock:
            pass

        if final_save:
            await self.save_if_dirty()

    async def save_now(self) -> bool:
        """Save unconditionally. Returns whether anything was written."""
        return await self._persist(force=True)

    async def save_if_dirty(self) -> bool:
        """Save only if there is something new. Returns whether anything was written."""
        return await self._persist(force=False)

    # --- internals --------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            await self._clock.sleep(self._interval_s)
            try:
                # Shielded: once a write has started it finishes, even if the session
                # is torn down underneath it.
                await asyncio.shield(self.save_if_dirty())
            except StorageError:
                # A failed autosave must never end the session; the next tick retries.
                log.warning(
                    "autosave.failed",
                    session_id=self._working_copy.session.session_id,
                    exc_info=True,
                )

    async def _persist(self, *, force: bool) -> bool:
        async with self._lock:
            if not force and not self._working_copy.dirty:
                return False

            seq = self._working_copy.log.last_seq
            document = self._working_copy.to_document()

            await self._storage.save(self._working_copy.storage_key(), document)

            self._working_copy.mark_saved(at=self._clock.now(), up_to_seq=seq)
            self._save_count += 1

            log.info(
                "session.saved",
                session_id=self._working_copy.session.session_id,
                seq=seq,
                changes=len(self._working_copy.log),
            )
            await self._announce(seq)
            return True

    async def _announce(self, seq: int) -> None:
        """Tell whoever is listening. A listener that fails must not fail the save."""
        at = self._working_copy.last_saved_at
        if at is None:  # pragma: no cover — mark_saved always sets it
            return

        for listener in list(self._listeners):
            try:
                await listener(at, seq)
            except Exception:
                log.warning("autosave.listener_failed", exc_info=True)

"""Per-session turn serialization (PLAN.md 4.4).

In-process locks are a convenience for single-instance deployment; correctness
comes from the store's conditional writes. From phase 3 the agent's turn loop
holds a session's lock for the whole turn; checkpoints wait briefly, then 409.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager


class TurnInProgress(Exception):
    """The session's turn lock could not be acquired within the timeout."""


class SessionLocks:
    def __init__(self) -> None:
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def lock(self, session_id: str) -> asyncio.Lock:
        return self._locks[session_id]

    @asynccontextmanager
    async def acquire(self, session_id: str, *, timeout: float) -> AsyncIterator[None]:
        lock = self._locks[session_id]
        try:
            await asyncio.wait_for(lock.acquire(), timeout=timeout)
        except TimeoutError:
            raise TurnInProgress(session_id) from None
        try:
            yield
        finally:
            lock.release()

"""An in-memory StoragePort that records what it was asked to do."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from interview_agent.errors import StorageError
from interview_agent.ports.storage import StoredDocument


class FakeStorage:
    """Keeps documents in a dict and counts the calls.

    ``save_delay`` makes a write slow enough to test that a second one cannot join
    it; ``fail_next_save`` makes one fail without breaking the adapter afterwards.
    """

    def __init__(self, *, save_delay: float = 0.0) -> None:
        """Start empty."""
        self.documents: dict[str, dict[str, Any]] = {}
        self.save_calls: list[str] = []
        self.load_calls: list[str] = []
        self.fail_next_save = False
        self.fail_everything = False
        self.max_concurrent_saves = 0
        self._save_delay = save_delay
        self._in_flight = 0

    def set_save_delay(self, seconds: float) -> None:
        """Make every subsequent write slow, so a caller that waits can be caught."""
        self._save_delay = seconds

    async def save(self, key: str, document: StoredDocument) -> None:
        """Record and store a document, honouring the configured delay."""
        self._in_flight += 1
        self.max_concurrent_saves = max(self.max_concurrent_saves, self._in_flight)

        try:
            if self._save_delay:
                await asyncio.sleep(self._save_delay)

            if self.fail_everything:
                raise StorageError("The fake was told to fail everything.", details={"key": key})

            if self.fail_next_save:
                self.fail_next_save = False
                raise StorageError("The fake was told to fail this write.", details={"key": key})

            self.save_calls.append(key)
            self.documents[key] = copy.deepcopy(dict(document))
        finally:
            self._in_flight -= 1

    async def load(self, key: str) -> StoredDocument:
        """Return a stored document."""
        self.load_calls.append(key)

        if key not in self.documents:
            raise StorageError("Nothing is stored under that key.", details={"key": key})
        return copy.deepcopy(self.documents[key])

    async def exists(self, key: str) -> bool:
        """Whether anything is stored at ``key``."""
        if self.fail_everything:
            raise StorageError("The fake was told to fail everything.", details={"key": key})
        return key in self.documents

    @property
    def save_count(self) -> int:
        """How many writes have completed."""
        return len(self.save_calls)

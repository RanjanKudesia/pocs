"""Port for telling the time and waiting, so neither is real in a test."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable


@runtime_checkable
class ClockPort(Protocol):
    """The only source of 'now' and of waiting anywhere in the service.

    Injected so autosave timing can be exercised without a test ever sleeping.
    """

    def now(self) -> datetime:
        """Return the current time, timezone-aware and in UTC."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait for ``seconds`` to pass."""
        ...

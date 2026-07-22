"""The real clock: UTC wall time and asyncio waiting."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime


class SystemClock:
    """Reads the system clock. The only implementation that actually waits."""

    def now(self) -> datetime:
        """Return the current UTC time, timezone-aware."""
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        """Yield to the event loop for ``seconds``."""
        await asyncio.sleep(seconds)

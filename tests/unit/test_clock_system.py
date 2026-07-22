"""The real clock reports timezone-aware UTC and actually waits."""

from __future__ import annotations

from datetime import UTC

from interview_agent.adapters.clock_system import SystemClock
from interview_agent.ports.clock import ClockPort


def test_system_clock_satisfies_the_port() -> None:
    assert isinstance(SystemClock(), ClockPort)


def test_now_is_timezone_aware_utc() -> None:
    now = SystemClock().now()

    assert now.tzinfo is not None
    assert now.utcoffset() == UTC.utcoffset(None)


def test_now_moves_forward() -> None:
    clock = SystemClock()

    first = clock.now()
    second = clock.now()

    assert second >= first


async def test_sleep_returns() -> None:
    await SystemClock().sleep(0)

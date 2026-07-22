"""Logging emits parseable JSON and carries bound correlation identifiers."""

from __future__ import annotations

import json

import pytest

from interview_agent.logging import (
    bind_correlation,
    clear_correlation,
    configure_logging,
    correlation_scope,
    get_logger,
)


@pytest.fixture(autouse=True)
def _json_logging() -> None:
    configure_logging(level="DEBUG", json_output=True)
    clear_correlation()


def test_logger_emits_json(capsys: pytest.CaptureFixture[str]) -> None:
    bind_correlation(session_id="sess-1", turn_id="turn-7")

    get_logger("test").info("commit.applied", seq=3)

    line = capsys.readouterr().out.strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["event"] == "commit.applied"
    assert payload["session_id"] == "sess-1"
    assert payload["turn_id"] == "turn-7"
    assert payload["seq"] == 3
    assert payload["level"] == "info"
    assert "timestamp" in payload


def test_correlation_scope_restores_previous_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bind_correlation(session_id="sess-1")

    with correlation_scope(turn_id="turn-1"):
        get_logger("test").info("inside")
    get_logger("test").info("outside")

    inside, outside = (json.loads(line) for line in capsys.readouterr().out.strip().splitlines())
    assert inside["turn_id"] == "turn-1"
    assert "turn_id" not in outside
    assert outside["session_id"] == "sess-1"


def test_level_filter_suppresses_below_threshold(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(level="WARNING", json_output=True)

    get_logger("test").info("should.not.appear")

    assert capsys.readouterr().out.strip() == ""

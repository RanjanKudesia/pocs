"""The exception hierarchy is rooted correctly and renders a consistent envelope."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from interview_agent.errors import (
    InterviewAgentError,
    InvalidAnchorError,
    SessionAlreadyActiveError,
    UnscopedChangeError,
)

ALL_ERRORS = [
    InvalidAnchorError,
    SessionAlreadyActiveError,
    UnscopedChangeError,
]


@pytest.mark.parametrize("error_type", ALL_ERRORS)
def test_every_error_descends_from_root(error_type: type[InterviewAgentError]) -> None:
    assert issubclass(error_type, InterviewAgentError)


@pytest.mark.parametrize("error_type", ALL_ERRORS)
def test_every_error_declares_code_and_status(error_type: type[InterviewAgentError]) -> None:
    assert error_type.code != InterviewAgentError.code
    assert isinstance(error_type.status, HTTPStatus)


def test_envelope_contains_code_message_and_details() -> None:
    error = UnscopedChangeError(
        "The change named one line but would alter another.",
        details={"named": ["weekly_sales.meaning"], "touched": ["shops.meaning"]},
    )

    envelope = error.to_envelope(client_ref="ref-9")

    assert envelope == {
        "type": "error",
        "code": "unscoped_change",
        "message": "The change named one line but would alter another.",
        "details": {"named": ["weekly_sales.meaning"], "touched": ["shops.meaning"]},
        "client_ref": "ref-9",
    }


def test_envelope_omits_optional_fields_when_absent() -> None:
    envelope = SessionAlreadyActiveError("Beverages already has an open session.").to_envelope()

    assert set(envelope) == {"type", "code", "message"}

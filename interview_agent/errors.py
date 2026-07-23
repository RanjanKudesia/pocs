"""The service's single exception hierarchy and its mapping to transport error envelopes."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any


class InterviewAgentError(Exception):
    """Root of every error this service raises deliberately.

    Carries the two things a boundary needs to build an error envelope: a stable
    machine-readable ``code`` and an HTTP status. Subclasses set both as class
    attributes; instances may attach structured ``details``.
    """

    code: str = "internal_error"
    status: HTTPStatus = HTTPStatus.INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        """Record the human-readable message and any structured detail."""
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def to_envelope(self, *, client_ref: str | None = None) -> dict[str, Any]:
        """Render this error in the envelope shape shared by REST and WebSocket."""
        envelope: dict[str, Any] = {
            "type": "error",
            "code": self.code,
            "message": self.message,
        }
        if self.details:
            envelope["details"] = self.details
        if client_ref is not None:
            envelope["client_ref"] = client_ref
        return envelope


# --- configuration and startup -------------------------------------------------


class ConfigurationError(InterviewAgentError):
    """The service is misconfigured and cannot serve requests."""

    code = "configuration_error"


# --- domain --------------------------------------------------------------------


class DomainError(InterviewAgentError):
    """A rule of the domain model was broken."""

    code = "domain_error"
    status = HTTPStatus.UNPROCESSABLE_ENTITY


class InvalidAnchorError(DomainError):
    """An anchor string is not a well-formed address."""

    code = "invalid_anchor"


# --- commit engine -------------------------------------------------------------


class CommitError(InterviewAgentError):
    """A change could not be committed."""

    code = "commit_error"
    status = HTTPStatus.UNPROCESSABLE_ENTITY


class UnscopedChangeError(CommitError):
    """A change would touch an anchor it did not name."""

    code = "unscoped_change"


class ConfirmationRequiredError(CommitError):
    """A change is large enough that it needs explicit human confirmation first."""

    code = "confirmation_required"
    status = HTTPStatus.CONFLICT


# --- sessions ------------------------------------------------------------------


class SessionError(InterviewAgentError):
    """Something about the session lifecycle is wrong."""

    code = "session_error"
    status = HTTPStatus.BAD_REQUEST


class SessionNotFoundError(SessionError):
    """No active session with that identifier."""

    code = "session_not_found"
    status = HTTPStatus.NOT_FOUND


class SessionAlreadyActiveError(SessionError):
    """A category already has an active session; sessions are never resumed."""

    code = "session_already_active"
    status = HTTPStatus.CONFLICT


class SessionNotFinishableError(SessionError):
    """Blocking coverage is incomplete, so the session cannot be finished."""

    code = "session_not_finishable"
    status = HTTPStatus.UNPROCESSABLE_ENTITY


class LookupRequestError(InterviewAgentError):
    """A lookup was asked for that this service does not offer, or asked for wrongly."""

    code = "lookup_request_invalid"
    status = HTTPStatus.UNPROCESSABLE_ENTITY


# --- ports and adapters --------------------------------------------------------


class AdapterError(InterviewAgentError):
    """An outbound dependency failed."""

    code = "adapter_error"
    status = HTTPStatus.BAD_GATEWAY


class StorageError(AdapterError):
    """Reading from or writing to storage failed."""

    code = "storage_error"


class UpstreamArtifactError(AdapterError):
    """An upstream artifact (JSON 1 / JSON 2) is missing or unreadable."""

    code = "upstream_artifact_error"


class PromptError(InterviewAgentError):
    """A prompt could not be loaded or rendered."""

    code = "prompt_error"


class LLMError(AdapterError):
    """The model call failed."""

    code = "llm_error"


class LLMTimeoutError(LLMError):
    """The model did not respond within the configured timeout."""

    code = "llm_timeout"
    status = HTTPStatus.GATEWAY_TIMEOUT


class LLMResponseInvalidError(LLMError):
    """The model's output failed validation, including after the single repair attempt."""

    code = "llm_response_invalid"


# --- transport -----------------------------------------------------------------


class ProtocolError(InterviewAgentError):
    """A client message was malformed or arrived out of contract."""

    code = "protocol_error"
    status = HTTPStatus.BAD_REQUEST


class MessageTooLargeError(ProtocolError):
    """A client frame was larger than the channel will read."""

    code = "message_too_large"
    status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE


class RateLimitedError(ProtocolError):
    """A session is taking turns faster than the channel will serve them."""

    code = "rate_limited"
    status = HTTPStatus.TOO_MANY_REQUESTS


class TurnTimedOutError(ProtocolError):
    """A turn took longer than the channel will wait for it."""

    code = "turn_timed_out"
    status = HTTPStatus.GATEWAY_TIMEOUT


class NotReadyError(InterviewAgentError):
    """A dependency the service needs is not answering."""

    code = "not_ready"
    status = HTTPStatus.SERVICE_UNAVAILABLE


class ConnectionAlreadyOpenError(ProtocolError):
    """A second WebSocket connection was opened for a session that already has one."""

    code = "connection_already_open"
    status = HTTPStatus.CONFLICT

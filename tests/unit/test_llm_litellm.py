"""The LiteLLM adapter, exercised with litellm.acompletion replaced by a script.

Never a real provider. The only opt-in path to one is `@pytest.mark.live_llm`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import BaseModel

from interview_agent.adapters import llm_litellm
from interview_agent.adapters.llm_litellm import LiteLLMClient
from interview_agent.errors import LLMError, LLMResponseInvalidError, LLMTimeoutError
from interview_agent.ports.llm import LLMPort
from tests.fakes.fake_clock import FakeClock

VARIABLES = {"summary": "confirmed what one row of Weekly Sales means", "focus_anchor": "x.y"}


class Reflection(BaseModel):
    """The shape the reflect prompt must produce."""

    line: str


class _Message:
    def __init__(self, content: str) -> None:
        self.content = content


class _Choice:
    def __init__(self, content: str) -> None:
        self.message = _Message(content)


class _Usage:
    def __init__(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class _Response:
    def __init__(self, content: str, *, tokens: tuple[int, int] = (120, 18)) -> None:
        self.choices = [_Choice(content)]
        self.usage = _Usage(*tokens)


class APITimeout(TimeoutError):
    """Stands in for litellm.Timeout, whose name the adapter recognises by suffix."""


class RateLimitError(Exception):
    """Stands in for a 429."""

    status_code = 429


class InternalServerError(Exception):
    """Stands in for a 500."""

    status_code = 503


class BadRequestError(Exception):
    """Stands in for a 400 — never worth retrying."""

    status_code = 400


class Script:
    """Replaces litellm.acompletion and records the kwargs it was called with."""

    def __init__(self, *replies: object) -> None:
        """Queue the replies litellm will appear to give, in order."""
        self.replies = list(replies)
        self.kwargs: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Any:
        """Stand in for litellm.acompletion."""
        self.kwargs.append(kwargs)

        if not self.replies:
            raise AssertionError("litellm was called more times than the script allows.")

        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def call_count(self) -> int:
        """How many times litellm was called."""
        return len(self.kwargs)

    def messages(self, index: int) -> Sequence[dict[str, str]]:
        """The messages sent on one call."""
        return list(self.kwargs[index]["messages"])


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(auto_advance=True)


def _client(clock: FakeClock, **overrides: Any) -> LiteLLMClient:
    settings: dict[str, Any] = {
        "model": "test/model",
        "timeout_s": 30.0,
        "max_attempts": 3,
        "backoff_base_s": 0.5,
        "seed": 7,
    }
    settings.update(overrides)
    return LiteLLMClient(clock, **settings)


def _install(monkeypatch: pytest.MonkeyPatch, script: Script) -> Script:
    monkeypatch.setattr(llm_litellm.litellm, "acompletion", script)
    monkeypatch.setattr(llm_litellm.litellm, "completion_cost", lambda **_: 0.0012)
    return script


async def _reflect(client: LiteLLMClient) -> Any:
    return await client.complete(
        prompt_name="reflect_change",
        variables=VARIABLES,
        response_model=Reflection,
    )


# --- the happy path --------------------------------------------------------------


def test_adapter_satisfies_the_port(clock: FakeClock) -> None:
    assert isinstance(_client(clock), LLMPort)


async def test_valid_response_parses_into_model(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, Script(_Response(json.dumps({"line": "Recorded that."}))))

    result = await _reflect(_client(clock))

    assert result.parsed.line == "Recorded that."
    assert result.repaired is False
    assert result.attempts == 1


async def test_result_records_latency_and_tokens(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, Script(_Response(json.dumps({"line": "Done."}), tokens=(310, 24))))

    result = await _reflect(_client(clock))

    assert result.latency_ms > 0
    assert result.input_tokens == 310
    assert result.output_tokens == 24
    assert result.cost_usd == 0.0012
    assert result.prompt_name == "reflect_change"
    assert result.prompt_version == "1"
    assert result.model == "test/model"


async def test_temperature_is_zero(clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _install(monkeypatch, Script(_Response(json.dumps({"line": "Done."}))))

    await _reflect(_client(clock))

    assert script.kwargs[0]["temperature"] == 0.0
    assert script.kwargs[0]["response_format"] == {"type": "json_object"}
    assert script.kwargs[0]["timeout"] == 30.0


async def test_a_per_call_timeout_overrides_the_default(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(_Response(json.dumps({"line": "Done."}))))

    await _client(clock).complete(
        prompt_name="reflect_change",
        variables=VARIABLES,
        response_model=Reflection,
        timeout_s=2.5,
    )

    assert script.kwargs[0]["timeout"] == 2.5


async def test_a_fenced_reply_is_still_read(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    fenced = '```json\n{"line": "Recorded that."}\n```'
    _install(monkeypatch, Script(_Response(fenced)))

    result = await _reflect(_client(clock))

    assert result.parsed.line == "Recorded that."


async def test_cost_is_optional(clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, Script(_Response(json.dumps({"line": "Done."}))))

    def _explode(**_: Any) -> float:
        raise RuntimeError("no pricing for this model")

    monkeypatch.setattr(llm_litellm.litellm, "completion_cost", _explode)

    assert (await _reflect(_client(clock))).cost_usd is None


# --- repair ----------------------------------------------------------------------


async def test_malformed_json_triggers_single_repair_then_succeeds(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(
        monkeypatch,
        Script(_Response("I think it went well!"), _Response(json.dumps({"line": "Recorded."}))),
    )

    result = await _reflect(_client(clock))

    assert result.parsed.line == "Recorded."
    assert result.repaired is True
    assert script.call_count == 2


async def test_the_repair_call_shows_the_model_what_was_wrong(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(
        monkeypatch,
        Script(_Response(json.dumps({"wrong_field": "x"})), _Response(json.dumps({"line": "Ok."}))),
    )

    await _reflect(_client(clock))

    repair = script.messages(1)
    assert len(repair) == 3
    assert repair[1]["role"] == "assistant"
    assert "JSON only" in repair[2]["content"]
    assert "line" in repair[2]["content"]


async def test_repeated_malformed_json_raises(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(_Response("nope"), _Response("still nope")))

    with pytest.raises(LLMResponseInvalidError):
        await _reflect(_client(clock))

    assert script.call_count == 2


async def test_validation_error_is_not_retried_as_transient(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two calls, and no backoff: an unusable shape is not a transient failure."""
    _install(monkeypatch, Script(_Response("nope"), _Response("still nope")))

    with pytest.raises(LLMResponseInvalidError):
        await _reflect(_client(clock))

    assert clock.sleeps == []


# --- retries ---------------------------------------------------------------------


async def test_timeout_retries_then_raises_after_limit(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(APITimeout(), APITimeout(), APITimeout()))
    monkeypatch.setattr(llm_litellm, "_transient_types", lambda: (APITimeout,))

    with pytest.raises(LLMTimeoutError):
        await _reflect(_client(clock))

    assert script.call_count == 3
    assert len(clock.sleeps) == 2


async def test_rate_limit_retried_with_backoff(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, Script(RateLimitError(), _Response(json.dumps({"line": "Done."}))))

    result = await _reflect(_client(clock))

    assert result.parsed.line == "Done."
    assert len(clock.sleeps) == 1
    assert 0.375 <= clock.sleeps[0] <= 0.625, "0.5s base, plus or minus 25% jitter"


async def test_backoff_grows_between_attempts(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(
        monkeypatch,
        Script(
            InternalServerError(), InternalServerError(), _Response(json.dumps({"line": "Done."}))
        ),
    )

    await _reflect(_client(clock))

    assert len(clock.sleeps) == 2
    assert clock.sleeps[1] > clock.sleeps[0]


async def test_a_bad_request_is_not_retried(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(BadRequestError()))

    with pytest.raises(LLMError):
        await _reflect(_client(clock))

    assert script.call_count == 1
    assert clock.sleeps == []


async def test_a_reply_with_no_content_is_an_error(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Empty:
        def __init__(self) -> None:
            self.choices: list[object] = []

    _install(monkeypatch, Script(_Empty()))

    with pytest.raises(LLMError):
        await _reflect(_client(clock))


async def test_a_reply_with_no_usage_still_returns(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _NoUsage:
        def __init__(self) -> None:
            self.choices = [_Choice(json.dumps({"line": "Done."}))]

    _install(monkeypatch, Script(_NoUsage()))

    result = await _reflect(_client(clock))

    assert result.input_tokens == 0
    assert result.output_tokens == 0


# --- prompts ---------------------------------------------------------------------


async def test_a_missing_variable_fails_before_the_model_is_called(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(_Response(json.dumps({"line": "Done."}))))

    with pytest.raises(Exception, match="focus_anchor"):
        await _client(clock).complete(
            prompt_name="reflect_change",
            variables={"summary": "something"},
            response_model=Reflection,
        )

    assert script.call_count == 0


async def test_a_builtin_timeout_is_retried_and_reported_as_one(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(monkeypatch, Script(TimeoutError(), TimeoutError(), TimeoutError()))

    with pytest.raises(LLMTimeoutError):
        await _reflect(_client(clock, max_attempts=3))

    assert script.call_count == 3


async def test_an_error_we_raised_ourselves_is_passed_through(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, Script(LLMError("The gateway refused the model name.")))

    with pytest.raises(LLMError, match="gateway"):
        await _reflect(_client(clock))


async def test_a_reply_that_is_not_json_at_all_is_repaired_once(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _install(
        monkeypatch, Script(_Response("{"), _Response(json.dumps({"line": "Recorded."})))
    )

    result = await _reflect(_client(clock))

    assert result.repaired is True
    assert "could not be read" in script.messages(1)[2]["content"]


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        (APITimeout(), True),
        (TimeoutError(), True),
        (RateLimitError(), True),
        (InternalServerError(), True),
        (BadRequestError(), False),
        (LLMResponseInvalidError("twice"), False),
        (RuntimeError("something else"), False),
    ],
)
def test_only_the_right_failures_are_worth_retrying(error: Exception, transient: bool) -> None:
    """The rule the brief is explicit about: an unusable shape is never retried."""
    assert llm_litellm._is_transient(error) is transient

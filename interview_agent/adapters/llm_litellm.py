"""The LiteLLM adapter. The only file in this repository that imports ``litellm``.

Everything a model call needs to be safe lives here: temperature zero, JSON output,
validation against the caller's model, exactly one repair attempt, and bounded
retries for transient failures only. An architecture test enforces the isolation.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Mapping
from typing import Any

import litellm
from pydantic import BaseModel, ValidationError

from interview_agent.agent import prompts
from interview_agent.errors import LLMError, LLMResponseInvalidError, LLMTimeoutError
from interview_agent.logging import get_logger
from interview_agent.ports.clock import ClockPort
from interview_agent.ports.llm import LLMResult

log = get_logger(__name__)

JSON_RESPONSE_FORMAT = {"type": "json_object"}
JITTER = 0.25

TOO_MANY_REQUESTS = 429
SERVER_ERRORS = range(500, 600)

REPAIR_INSTRUCTION = (
    "Your previous reply could not be read. It must be JSON only, with no commentary "
    "and no code fences. This is what was wrong:\n\n{errors}\n\nReply again, JSON only."
)


class LiteLLMClient:
    """Calls a model through LiteLLM and returns validated output.

    Retries only what is worth retrying — timeouts, rate limits and server errors —
    with exponential backoff and jitter, waiting through the injected clock so tests
    never sleep. A reply that fails validation is asked once more, with the errors
    appended, and never retried beyond that: a model that cannot produce the shape
    twice will not produce it on the fifth attempt either.
    """

    def __init__(
        self,
        clock: ClockPort,
        *,
        model: str,
        timeout_s: float = 60.0,
        temperature: float = 0.0,
        base_url: str | None = None,
        max_attempts: int = 3,
        backoff_base_s: float = 0.5,
        seed: int | None = None,
    ) -> None:
        """Bind the client to one model and the limits it runs under."""
        self._clock = clock
        self._model = model
        self._timeout_s = timeout_s
        self._temperature = temperature
        self._base_url = base_url
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._random = random.Random(seed)  # noqa: S311 — jitter, not security

    async def complete[ModelT: BaseModel](
        self,
        *,
        prompt_name: str,
        variables: Mapping[str, Any],
        response_model: type[ModelT],
        timeout_s: float | None = None,
    ) -> LLMResult[ModelT]:
        """Render the prompt, call the model, and return validated output."""
        prompt = prompts.load(prompt_name)
        rendered = prompt.render(variables)

        messages: list[dict[str, str]] = [{"role": "user", "content": rendered}]
        started = time.perf_counter()

        response, calls = await self._call_with_retries(messages, timeout_s)
        parsed, repaired, extra_calls, response = await self._parse_or_repair(
            response, messages, response_model, timeout_s
        )

        latency_ms = (time.perf_counter() - started) * 1000
        usage = _usage(response)

        result = LLMResult[response_model](  # type: ignore[valid-type]  # runtime-parameterised
            parsed=parsed,
            prompt_name=prompt.name,
            prompt_version=prompt.version,
            model=self._model,
            latency_ms=latency_ms,
            input_tokens=usage[0],
            output_tokens=usage[1],
            cost_usd=_cost(response),
            attempts=calls + extra_calls,
            repaired=repaired,
        )

        log.info(
            "llm.completed",
            prompt=result.prompt_name,
            prompt_version=result.prompt_version,
            model=result.model,
            latency_ms=round(result.latency_ms, 1),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=result.cost_usd,
            attempts=result.attempts,
            repaired=result.repaired,
        )
        return result

    # --- calling ----------------------------------------------------------------

    async def _call_with_retries(
        self, messages: list[dict[str, str]], timeout_s: float | None
    ) -> tuple[Any, int]:
        last: Exception | None = None

        # no branch: the loop always returns, breaks or raises — it never runs out.
        for attempt in range(1, self._max_attempts + 1):  # pragma: no branch
            try:
                return await self._call(messages, timeout_s), attempt
            except Exception as exc:
                if not _is_transient(exc):
                    raise _as_error(exc) from exc

                last = exc
                if attempt == self._max_attempts:
                    break

                await self._clock.sleep(self._backoff_for(attempt))
                log.warning("llm.retrying", attempt=attempt, error=type(exc).__name__)

        raise _as_error(last) from last

    async def _call(self, messages: list[dict[str, str]], timeout_s: float | None) -> Any:
        return await litellm.acompletion(
            model=self._model,
            messages=messages,
            temperature=self._temperature,
            timeout=timeout_s if timeout_s is not None else self._timeout_s,
            response_format=JSON_RESPONSE_FORMAT,
            api_base=self._base_url,
        )

    def _backoff_for(self, attempt: int) -> float:
        base = self._backoff_base_s * (2 ** (attempt - 1))
        jitter = float(self._random.uniform(-JITTER, JITTER))
        return float(base * (1 + jitter))

    # --- parsing ----------------------------------------------------------------

    async def _parse_or_repair[ModelT: BaseModel](
        self,
        response: Any,
        messages: list[dict[str, str]],
        response_model: type[ModelT],
        timeout_s: float | None,
    ) -> tuple[ModelT, bool, int, Any]:
        content = _content(response)

        try:
            return response_model.model_validate_json(_strip_fences(content)), False, 0, response
        except (ValidationError, ValueError) as exc:
            first = exc
            log.warning("llm.response_invalid", attempt=1, problem=str(first)[:200])

        repair = [
            *messages,
            {"role": "assistant", "content": content},
            {"role": "user", "content": REPAIR_INSTRUCTION.format(errors=_describe(first))},
        ]
        repaired_response, calls = await self._call_with_retries(repair, timeout_s)

        try:
            parsed = response_model.model_validate_json(_strip_fences(_content(repaired_response)))
        except (ValidationError, ValueError) as second:
            raise LLMResponseInvalidError(
                "The model could not produce a usable answer, twice.",
                details={"model": self._model, "error": _describe(second)[:500]},
            ) from second

        return parsed, True, calls, repaired_response


# --- reading what LiteLLM returned ----------------------------------------------


def _content(response: Any) -> str:
    try:
        content = response.choices[0].message.content
    except (AttributeError, IndexError, KeyError) as exc:
        raise LLMError("The model's reply had no content.") from exc
    return str(content or "")


def _usage(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0, 0
    return int(getattr(usage, "prompt_tokens", 0) or 0), int(
        getattr(usage, "completion_tokens", 0) or 0
    )


def _cost(response: Any) -> float | None:
    try:
        cost = litellm.completion_cost(completion_response=response)
    except Exception:
        return None
    return float(cost) if cost is not None else None


def _strip_fences(content: str) -> str:
    text = content.strip()
    if not text.startswith("```"):
        return text

    without_open = text.split("\n", 1)[1] if "\n" in text else ""
    return without_open.rsplit("```", 1)[0].strip()


def _describe(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return json.dumps(
            [
                {"field": ".".join(str(part) for part in item["loc"]), "problem": item["msg"]}
                for item in error.errors()
            ]
        )
    # Defensive: pydantic raises ValidationError even for unparseable JSON, so this
    # only catches a ValueError from somewhere we have not thought of.
    return str(error)  # pragma: no cover


# --- classifying failures --------------------------------------------------------


def _transient_types() -> tuple[type[Exception], ...]:
    names = (
        "Timeout",
        "RateLimitError",
        "APIConnectionError",
        "ServiceUnavailableError",
        "InternalServerError",
        "APIError",
    )
    found = [getattr(litellm, name, None) for name in names]
    return tuple(item for item in found if isinstance(item, type) and issubclass(item, Exception))


def _is_transient(error: Exception) -> bool:
    """Whether this is worth trying again. Validation failures never are."""
    if isinstance(error, ValidationError | LLMResponseInvalidError):
        return False

    if isinstance(error, TimeoutError):
        return True

    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status == TOO_MANY_REQUESTS or status in SERVER_ERRORS

    return isinstance(error, _transient_types())


def _as_error(error: Exception | None) -> LLMError:
    if error is None:  # pragma: no cover — only reached with an empty retry loop
        return LLMError("The model call failed for an unknown reason.")

    if isinstance(error, LLMError):
        return error

    if isinstance(error, TimeoutError) or type(error).__name__.endswith("Timeout"):
        return LLMTimeoutError("The model did not answer in time.")

    return LLMError(f"The model call failed: {type(error).__name__}.")

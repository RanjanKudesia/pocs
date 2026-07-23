"""A scripted LLMPort. No test in this suite ever reaches a real model."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from interview_agent.agent import prompts
from interview_agent.errors import LLMError, LLMResponseInvalidError, LLMTimeoutError
from interview_agent.ports.llm import LLMResult


class Call(BaseModel, frozen=True):
    """One call the fake received, kept so a test can assert on what was asked."""

    prompt_name: str
    variables: dict[str, Any]
    rendered: str


class FakeLLM:
    """Returns queued replies in order, and records everything it was asked.

    Queue a ``BaseModel`` to have it returned as-is, a ``str`` to have it parsed as
    the caller's model would parse real output (so malformed text can be simulated),
    or an ``Exception`` to have it raised.
    """

    def __init__(self, *, delay: float = 0.0) -> None:
        """Start with an empty script.

        ``delay`` makes every call take a moment, so a test can prove that something
        was sent to the client before any model work began.
        """
        self.calls: list[Call] = []
        self.blocked = asyncio.Event()
        self.blocked.set()
        self._delay = delay
        self._queue: list[BaseModel | str | Exception] = []

    # --- scripting ---------------------------------------------------------------

    def queue(self, *replies: BaseModel | str | Exception) -> FakeLLM:
        """Add replies to the end of the script. Returns self, so calls chain."""
        self._queue.extend(replies)
        return self

    def block(self) -> None:
        """Make the next call wait, so a test can assert on what happened before it."""
        self.blocked.clear()

    def release(self) -> None:
        """Let a blocked call proceed."""
        self.blocked.set()

    # --- assertions --------------------------------------------------------------

    @property
    def call_count(self) -> int:
        """How many times the fake was called."""
        return len(self.calls)

    @property
    def prompts_used(self) -> list[str]:
        """The prompts asked for, in order."""
        return [call.prompt_name for call in self.calls]

    def last_call(self) -> Call:
        """The most recent call. Fails loudly if there was none."""
        if not self.calls:
            raise AssertionError("The model was never called.")
        return self.calls[-1]

    # --- the port ----------------------------------------------------------------

    async def complete[ModelT: BaseModel](
        self,
        *,
        prompt_name: str,
        variables: Mapping[str, Any],
        response_model: type[ModelT],
        timeout_s: float | None = None,  # noqa: ARG002 — part of the port's shape
    ) -> LLMResult[ModelT]:
        """Return the next scripted reply, recording what was asked for."""
        await self.blocked.wait()
        if self._delay:
            await asyncio.sleep(self._delay)

        rendered = prompts.load(prompt_name).render(variables)
        self.calls.append(
            Call(prompt_name=prompt_name, variables=dict(variables), rendered=rendered)
        )

        if not self._queue:
            raise AssertionError(
                f"The fake model was asked for '{prompt_name}' with nothing queued."
            )

        reply = self._queue.pop(0)

        if isinstance(reply, Exception):
            raise reply

        parsed = self._parse(reply, response_model)
        return LLMResult[response_model](  # type: ignore[valid-type]  # runtime-parameterised
            parsed=parsed,
            prompt_name=prompt_name,
            prompt_version="fake",
            model="fake/model",
            latency_ms=1.0,
            input_tokens=len(rendered) // 4,
            output_tokens=16,
            cost_usd=0.0,
        )

    def _parse[ModelT: BaseModel](
        self, reply: BaseModel | str, response_model: type[ModelT]
    ) -> ModelT:
        if isinstance(reply, response_model):
            return reply
        if isinstance(reply, BaseModel):
            return response_model.model_validate(reply.model_dump())

        try:
            return response_model.model_validate_json(reply)
        except (ValidationError, ValueError) as exc:
            raise LLMResponseInvalidError(
                "The scripted reply does not fit the model asked for.",
                details={"reply": reply[:200]},
            ) from exc


def timeout() -> LLMTimeoutError:
    """A timeout to queue."""
    return LLMTimeoutError("The fake model did not answer in time.")


def rate_limited() -> LLMError:
    """A rate limit to queue."""
    error = LLMError("The fake model is rate limited.")
    error.details["status_code"] = 429
    return error


def malformed(payload: object) -> str:
    """Serialise something that will not fit the caller's model."""
    return json.dumps(payload)

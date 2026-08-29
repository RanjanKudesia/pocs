"""LLM access via a LiteLLM proxy (OpenAI-compatible /chat/completions).

Failure policy per PLAN.md 4.5: hard per-call timeout, bounded retries with
jitter (max 2), then LlmUnavailable -- the turn fails visibly, REST reads are
untouched (degraded mode). The FakeLlm is the scripted test double used by the
agent/WS test suites; it and LiteLlmClient satisfy the same protocol.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import httpx

Message = dict[str, str]  # {"role": ..., "content": ...}

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class LlmError(Exception):
    """Base class for LLM-layer errors."""


class LlmUnavailable(LlmError):
    """The LLM could not be reached within the retry budget (degraded mode)."""


@dataclass
class Usage:
    """Rough per-session token accounting (PLAN.md 8, phase 5 observability)."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, prompt: int, completion: int) -> None:
        self.calls += 1
        self.prompt_tokens += prompt
        self.completion_tokens += completion

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }


class LlmClient(Protocol):
    usage: Usage

    async def complete(self, messages: Sequence[Message]) -> str: ...

    def stream(self, messages: Sequence[Message]) -> AsyncIterator[str]: ...


class LiteLlmClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._model = model
        self._max_retries = max_retries
        self._http = http or httpx.AsyncClient()
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = timeout_s
        self.usage = Usage()

    async def _post(self, payload: dict[str, object]) -> httpx.Response:
        """POST with the bounded-retry policy; raises LlmUnavailable when spent."""
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if attempt:
                await asyncio.sleep(0.25 * attempt + random.uniform(0, 0.25))
            try:
                resp = await self._http.post(
                    self._url, json=payload, headers=self._headers, timeout=self._timeout
                )
            except httpx.HTTPError as exc:
                last = exc
                continue
            if resp.status_code in _RETRYABLE_STATUS:
                last = LlmError(f"upstream returned {resp.status_code}")
                continue
            if resp.status_code != 200:
                raise LlmError(f"upstream returned {resp.status_code}: {resp.text[:500]}")
            return resp
        raise LlmUnavailable(f"LLM unreachable after {self._max_retries + 1} attempts: {last}")

    async def complete(self, messages: Sequence[Message]) -> str:
        resp = await self._post({"model": self._model, "messages": list(messages)})
        body = resp.json()
        usage = body.get("usage") or {}
        self.usage.add(int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        content = body["choices"][0]["message"]["content"]
        return str(content)

    async def stream(self, messages: Sequence[Message]) -> AsyncIterator[str]:
        """Yield content deltas from an SSE stream. Retries only before first byte."""
        last: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if attempt:
                await asyncio.sleep(0.25 * attempt + random.uniform(0, 0.25))
            try:
                async with self._http.stream(
                    "POST",
                    self._url,
                    json={"model": self._model, "messages": list(messages), "stream": True},
                    headers=self._headers,
                    timeout=self._timeout,
                ) as resp:
                    if resp.status_code in _RETRYABLE_STATUS:
                        last = LlmError(f"upstream returned {resp.status_code}")
                        continue
                    if resp.status_code != 200:
                        raise LlmError(f"upstream returned {resp.status_code}")
                    self.usage.add(0, 0)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line.removeprefix("data:").strip()
                        if data == "[DONE]":
                            return
                        delta = json.loads(data)["choices"][0].get("delta", {})
                        if content := delta.get("content"):
                            yield str(content)
                    return
            except httpx.HTTPError as exc:
                last = exc
                continue
        raise LlmUnavailable(f"LLM unreachable after {self._max_retries + 1} attempts: {last}")


class UnconfiguredLlm:
    """Stands in when no LiteLLM proxy is configured: chat degrades visibly
    (PLAN.md 4.5) while every REST read keeps working."""

    def __init__(self) -> None:
        self.usage = Usage()

    async def complete(self, messages: Sequence[Message]) -> str:
        raise LlmUnavailable(
            "no LLM configured: set REFINEMENT_LITELLM_BASE_URL and REFINEMENT_LITELLM_API_KEY"
        )

    async def stream(self, messages: Sequence[Message]) -> AsyncIterator[str]:
        await self.complete(messages)
        yield ""  # pragma: no cover - unreachable


@dataclass
class FakeLlm:
    """Scripted double: pops canned replies in order, records every prompt."""

    replies: list[str] = field(default_factory=list)
    calls: list[list[Message]] = field(default_factory=list)
    fail_with: Exception | None = None
    usage: Usage = field(default_factory=Usage)

    async def complete(self, messages: Sequence[Message]) -> str:
        self.calls.append(list(messages))
        if self.fail_with is not None:
            raise self.fail_with
        if not self.replies:
            raise AssertionError("FakeLlm ran out of scripted replies")
        self.usage.add(0, 0)
        return self.replies.pop(0)

    async def stream(self, messages: Sequence[Message]) -> AsyncIterator[str]:
        text = await self.complete(messages)
        # stream in two chunks so tests exercise delta assembly
        mid = max(1, len(text) // 2)
        yield text[:mid]
        yield text[mid:]

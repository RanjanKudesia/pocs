"""Phase-3 tests: LiteLLM client failure policy (PLAN.md 4.5)."""

from __future__ import annotations

import json

import httpx
import pytest

from refinement.llm.client import FakeLlm, LiteLlmClient, LlmError, LlmUnavailable

MESSAGES = [{"role": "user", "content": "hi"}]


def ok_body(text: str) -> dict[str, object]:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }


def client_with(handler: httpx.MockTransport, retries: int = 2) -> LiteLlmClient:
    return LiteLlmClient(
        base_url="http://llm.test/v1",
        api_key="k",
        model="m",
        max_retries=retries,
        http=httpx.AsyncClient(transport=handler),
    )


async def test_complete_success_and_usage() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ok_body("hello"))

    c = client_with(httpx.MockTransport(handle))
    assert await c.complete(MESSAGES) == "hello"
    assert c.usage.as_dict() == {"calls": 1, "prompt_tokens": 7, "completion_tokens": 3}
    req = seen[0]
    assert req.url == "http://llm.test/v1/chat/completions"
    assert req.headers["Authorization"] == "Bearer k"
    assert json.loads(req.content)["model"] == "m"


async def test_retries_on_5xx_then_succeeds() -> None:
    codes = [503, 500]

    def handle(_: httpx.Request) -> httpx.Response:
        if codes:
            return httpx.Response(codes.pop(0))
        return httpx.Response(200, json=ok_body("ok"))

    assert await client_with(httpx.MockTransport(handle)).complete(MESSAGES) == "ok"


async def test_exhausted_retries_raise_unavailable() -> None:
    attempts = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("refused")

    with pytest.raises(LlmUnavailable):
        await client_with(httpx.MockTransport(handle)).complete(MESSAGES)
    assert attempts == 3  # bounded: 1 try + 2 retries, never forever


async def test_4xx_is_not_retried() -> None:
    attempts = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(401, text="bad key")

    with pytest.raises(LlmError):
        await client_with(httpx.MockTransport(handle)).complete(MESSAGES)
    assert attempts == 1


async def test_stream_parses_sse() -> None:
    def sse(chunks: list[str]) -> str:
        lines = ["data: " + json.dumps({"choices": [{"delta": {"content": c}}]}) for c in chunks]
        return "\n".join([*lines, "data: [DONE]", ""])

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse(["hel", "lo ", "there"]))

    got = [c async for c in client_with(httpx.MockTransport(handle)).stream(MESSAGES)]
    assert "".join(got) == "hello there"


async def test_fake_llm_scripts_and_records() -> None:
    fake = FakeLlm(replies=["one", "two"])
    assert await fake.complete(MESSAGES) == "one"
    assert [c async for c in fake.stream(MESSAGES)] == ["t", "wo"]
    assert len(fake.calls) == 2

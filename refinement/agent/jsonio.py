"""Structured-output helper: ask for JSON, parse, feed errors back, bounded."""

from __future__ import annotations

import json
from collections.abc import Sequence

from refinement.engine.model import Json
from refinement.llm.client import LlmClient, LlmError, Message


class LlmProtocolError(LlmError):
    """The model would not produce parseable JSON within the retry budget."""


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


async def ask_json(
    llm: LlmClient, messages: Sequence[Message], *, retries: int = 2
) -> dict[str, Json]:
    """complete() and parse a JSON object, retrying with the parse error fed back."""
    msgs = list(messages)
    last_err = ""
    for _ in range(retries + 1):
        raw = await llm.complete(msgs)
        try:
            parsed = json.loads(_strip_fences(raw))
        except json.JSONDecodeError as exc:
            last_err = str(exc)
        else:
            if isinstance(parsed, dict):
                return parsed
            last_err = f"expected a JSON object, got {type(parsed).__name__}"
        msgs = [
            *msgs,
            {"role": "assistant", "content": raw},
            {
                "role": "user",
                "content": f"That was not valid JSON ({last_err}). "
                "Reply with only the JSON object.",
            },
        ]
    raise LlmProtocolError(f"model would not produce valid JSON: {last_err}")

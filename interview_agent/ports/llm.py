"""Port for the one model boundary the service has."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class LLMResult[ModelT: BaseModel](BaseModel):
    """A validated model response, with what it cost to get it.

    ``parsed`` is already the caller's own model: nothing downstream ever sees raw
    model output, which is what keeps generated text out of the notes.
    """

    parsed: ModelT
    prompt_name: str
    prompt_version: str
    model: str
    latency_ms: float = Field(ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, description="If the provider reports it.")
    attempts: int = Field(default=1, ge=1, description="Calls made, including any repair.")
    repaired: bool = Field(
        default=False,
        description="Whether the first response failed validation and was asked again.",
    )


@runtime_checkable
class LLMPort(Protocol):
    """Renders a named prompt, calls a model, and returns validated output.

    The only asynchronous boundary the agent has to a model. Every implementation
    validates against ``response_model`` before returning — a caller cannot receive
    anything unvalidated.
    """

    async def complete[ModelT: BaseModel](
        self,
        *,
        prompt_name: str,
        variables: Mapping[str, Any],
        response_model: type[ModelT],
        timeout_s: float | None = None,
    ) -> LLMResult[ModelT]:
        """Run ``prompt_name`` with ``variables`` and parse the reply.

        Raises:
            PromptError: if the prompt is missing a variable, or does not exist.
            LLMTimeoutError: if the model did not answer in time.
            LLMResponseInvalidError: if the reply failed validation twice.
            LLMError: for any other model failure.
        """
        ...

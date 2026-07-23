"""The one opt-in path to a real provider. Deselected by default; never runs in CI.

Run it deliberately, with real credentials in the environment:

    IA_LLM_MODEL=anthropic/claude-sonnet-5 uv run pytest -m live_llm

It exists so that "the adapter works against a real model" is something somebody has
actually checked, rather than something the fake has only ever implied.
"""

from __future__ import annotations

import os

import pytest
from pydantic import BaseModel

from interview_agent.adapters.clock_system import SystemClock
from interview_agent.adapters.llm_litellm import LiteLLMClient
from interview_agent.settings import Settings

pytestmark = pytest.mark.live_llm

PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "AZURE_API_KEY", "GEMINI_API_KEY")

BANNED = ("grain", "foreign key", "cardinality", "schema", "primary key")


class Reflection(BaseModel):
    """The shape the reflect prompt must produce."""

    line: str


@pytest.fixture
def live_client() -> LiteLLMClient:
    if not any(os.environ.get(key) for key in PROVIDER_KEYS):
        pytest.skip(f"no provider credentials; set one of {', '.join(PROVIDER_KEYS)}")

    settings = Settings(_env_file=None)
    return LiteLLMClient(
        SystemClock(),
        model=settings.llm_model,
        timeout_s=settings.llm_timeout_s,
        temperature=settings.llm_temperature,
        base_url=settings.llm_base_url,
    )


async def test_a_real_model_returns_output_we_can_use(live_client: LiteLLMClient) -> None:
    """The whole boundary, for real: prompt file in, validated model out."""
    result = await live_client.complete(
        prompt_name="reflect_change",
        variables={
            "summary": "confirmed that one row of Weekly Sales is one product in one shop",
            "focus_anchor": "weekly_sales.meaning",
        },
        response_model=Reflection,
    )

    assert result.parsed.line.strip()
    assert result.prompt_name == "reflect_change"
    assert result.latency_ms > 0
    assert result.input_tokens > 0


async def test_a_real_model_keeps_to_business_language(live_client: LiteLLMClient) -> None:
    """The prompt forbids the technical vocabulary. Check a real model obeys it."""
    result = await live_client.complete(
        prompt_name="reflect_change",
        variables={
            "summary": "confirmed how Weekly Sales and Product List fit together",
            "focus_anchor": "rel.sales_to_products.status",
        },
        response_model=Reflection,
    )

    said = result.parsed.line.lower()
    assert not [word for word in BANNED if word in said]

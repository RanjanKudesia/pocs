"""Entry point: builds the store from settings and exposes `app` for uvicorn.

uv run uvicorn refinement.api.main:app --reload
"""

from __future__ import annotations

import boto3

from refinement.api.app import create_app
from refinement.config import Settings
from refinement.llm.client import LiteLlmClient, LlmClient, UnconfiguredLlm
from refinement.store.base import SessionStore
from refinement.store.dynamo import DynamoSessionStore
from refinement.store.memory import MemorySessionStore


def build_store(settings: Settings) -> SessionStore:
    if settings.store_backend == "memory":
        return MemorySessionStore()
    client = boto3.client(
        "dynamodb",
        region_name=settings.aws_region,
        endpoint_url=settings.aws_endpoint_url,
    )
    return DynamoSessionStore(client, settings.dynamo_table)


def build_llm(settings: Settings) -> LlmClient:
    if settings.litellm_base_url and settings.litellm_api_key:
        return LiteLlmClient(
            base_url=settings.litellm_base_url,
            api_key=settings.litellm_api_key,
            model=settings.litellm_model,
            timeout_s=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )
    return UnconfiguredLlm()


settings = Settings()
app = create_app(build_store(settings), settings, llm=build_llm(settings))

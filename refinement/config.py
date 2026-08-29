"""Service configuration. Everything comes from env vars (prefix REFINEMENT_)."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="REFINEMENT_", env_file=".env", extra="ignore")

    store_backend: Literal["memory", "dynamo"] = "memory"
    dynamo_table: str = "refinement"
    aws_region: str = "us-east-1"
    # point at DynamoDB Local in dev, e.g. http://localhost:8000
    aws_endpoint_url: str | None = None

    # size gate below Dynamo's 400 KB item cap (PLAN.md 7.3 open flag)
    max_document_bytes: int = 300_000
    # how long a checkpoint waits for an in-flight turn (PLAN.md 4.4)
    checkpoint_lock_timeout_s: float = 5.0

    # LiteLLM (used from phase 3 onward)
    litellm_base_url: str | None = None
    litellm_api_key: str | None = None
    litellm_model: str = "claude-sonnet-5"

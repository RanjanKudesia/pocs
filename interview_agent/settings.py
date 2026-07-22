"""Single source of configuration for the service, loaded from the environment."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["dev", "test", "prod"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


class Settings(BaseSettings):
    """Every runtime knob the service has. Nothing reads the environment directly."""

    model_config = SettingsConfigDict(
        env_prefix="IA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        frozen=True,
    )

    environment: Environment = "dev"
    log_level: LogLevel = "INFO"

    storage_root: Path = Field(
        default=Path(".data"),
        description="Filesystem root the local storage adapter writes session documents under.",
    )

    json1_path: Path = Field(
        default=Path("fixtures/json1_extraction.json"),
        description="Static stand-in for the upstream extraction artifact (JSON 1).",
    )
    json2_path: Path = Field(
        default=Path("fixtures/json2_relationship_graph.json"),
        description="Static stand-in for the upstream relationship graph (JSON 2).",
    )
    card_template_path: Path = Field(
        default=Path("fixtures/model_card.template.json"),
        description="Static placeholder showing the model card's outer shape.",
    )

    llm_model: str = Field(
        description="LiteLLM model identifier, e.g. 'anthropic/claude-sonnet-5'. Required.",
    )
    llm_timeout_s: float = Field(
        default=60.0,
        gt=0,
        description="Per-call timeout for the LLM adapter, in seconds.",
    )

    autosave_interval_s: int = Field(
        default=120,
        gt=0,
        description="How often the autosave task persists a dirty working copy, in seconds.",
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, constructed once."""
    return Settings()

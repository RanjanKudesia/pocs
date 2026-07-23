"""Single source of configuration for the service, loaded from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from interview_agent.errors import ConfigurationError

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
    llm_base_url: str | None = Field(
        default=None,
        description="Override the provider endpoint, e.g. for a gateway or a local model.",
    )
    llm_temperature: float = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        description="Zero everywhere. The notes are generated; the model is not creative.",
    )
    llm_max_attempts: int = Field(
        default=3,
        ge=1,
        description="Attempts per call for transient failures. Not for invalid output.",
    )
    llm_backoff_base_s: float = Field(
        default=0.5,
        gt=0,
        description="First backoff wait; doubles each retry, with jitter.",
    )

    max_note_text_chars: int = Field(
        default=600,
        gt=0,
        description="Longest a single line of the notes may be.",
    )
    validation_example_limit: int = Field(
        default=5,
        gt=0,
        description="How many example values a piece of evidence may list.",
    )
    lookup_max_results: int = Field(
        default=25,
        gt=0,
        description="Most values or rows a single lookup may put into the conversation.",
    )
    lookup_sample_seed: int = Field(
        default=20260723,
        description="Seed for sampled rows, so the same question gives the same answer.",
    )
    blast_radius_max_notes_removed: int = Field(
        default=3,
        ge=0,
        description="Above this many removed lines, a change needs explicit confirmation.",
    )
    blast_radius_max_proportion: float = Field(
        default=0.25,
        gt=0.0,
        le=1.0,
        description="Above this share of the document removed, a change needs confirmation.",
    )

    ws_max_message_bytes: int = Field(
        default=32_768,
        gt=0,
        description="Largest single frame the socket will read before refusing it.",
    )
    ws_rate_limit_per_minute: int = Field(
        default=60,
        gt=0,
        description="Most turns one session may take in a minute.",
    )
    ws_heartbeat_interval_s: int = Field(
        default=30,
        gt=0,
        description="How long the channel waits in silence before sending a heartbeat.",
    )
    ws_missed_heartbeats: int = Field(
        default=3,
        ge=1,
        description="Heartbeats a client may ignore before the socket is closed as dead.",
    )
    ws_turn_timeout_s: float = Field(
        default=120.0,
        gt=0,
        description="Longest one turn may take before it is abandoned and reported.",
    )
    shutdown_grace_s: float = Field(
        default=5.0,
        gt=0,
        description="How long shutdown waits for in-flight work before giving up.",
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


def unknown_settings_variables(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return every ``IA_`` variable that does not correspond to a setting.

    pydantic-settings ignores prefixed variables it does not recognise, so a typo
    like ``IA_LOG_LEVELL`` would otherwise be silently discarded. The startup
    check calls this and refuses to run rather than serve with a setting that the
    operator believes is applied.
    """
    known = {f"IA_{name.upper()}" for name in Settings.model_fields}
    present = environ if environ is not None else os.environ

    return tuple(sorted(key for key in present if key.startswith("IA_") and key not in known))


def check_environment(environ: Mapping[str, str] | None = None) -> None:
    """Fail loudly on a misspelt setting.

    Raises:
        ConfigurationError: if any ``IA_`` variable does not name a setting.
    """
    unknown = unknown_settings_variables(environ)
    if unknown:
        raise ConfigurationError(
            "These environment variables look like settings but are not: "
            + ", ".join(unknown)
            + ".",
            details={"unknown": list(unknown)},
        )

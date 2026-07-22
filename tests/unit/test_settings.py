"""Settings load from the environment and fail loudly when a required value is absent."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from interview_agent.errors import ConfigurationError
from interview_agent.settings import (
    Settings,
    check_environment,
    get_settings,
    unknown_settings_variables,
)


def test_settings_loads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IA_LLM_MODEL", "anthropic/claude-sonnet-5")
    monkeypatch.setenv("IA_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("IA_AUTOSAVE_INTERVAL_S", "30")
    monkeypatch.setenv("IA_STORAGE_ROOT", "/var/ia-store")

    settings = Settings(_env_file=None)

    assert settings.llm_model == "anthropic/claude-sonnet-5"
    assert settings.log_level == "DEBUG"
    assert settings.autosave_interval_s == 30
    assert settings.storage_root == Path("/var/ia-store")


@pytest.mark.usefixtures("clean_env")
def test_settings_missing_required_raises() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    message = str(excinfo.value)
    assert "llm_model" in message
    assert "required" in message.lower()


@pytest.mark.usefixtures("clean_env")
def test_settings_applies_defaults_for_optional_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IA_LLM_MODEL", "test/fake-model")

    settings = Settings(_env_file=None)

    assert settings.environment == "dev"
    assert settings.log_level == "INFO"
    assert settings.llm_timeout_s == 60.0
    assert settings.autosave_interval_s == 120
    assert settings.json1_path == Path("fixtures/json1_extraction.json")


@pytest.mark.usefixtures("clean_env")
def test_settings_rejects_out_of_range_enum_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IA_LLM_MODEL", "test/fake-model")
    monkeypatch.setenv("IA_LOG_LEVEL", "CHATTY")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    assert "log_level" in str(excinfo.value)


@pytest.mark.usefixtures("clean_env")
def test_settings_is_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IA_LLM_MODEL", "test/fake-model")
    settings = Settings(_env_file=None)

    with pytest.raises(ValidationError):
        settings.llm_model = "something/else"


@pytest.mark.parametrize("value", ["0", "-5"])
@pytest.mark.usefixtures("clean_env")
def test_settings_rejects_non_positive_autosave_interval(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("IA_LLM_MODEL", "test/fake-model")
    monkeypatch.setenv("IA_AUTOSAVE_INTERVAL_S", value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()


@pytest.mark.usefixtures("clean_env")
def test_check_environment_accepts_only_known_variables() -> None:
    check_environment({"IA_LLM_MODEL": "test/fake-model", "PATH": "/usr/bin"})


def test_unknown_settings_variables_spots_a_typo() -> None:
    assert unknown_settings_variables({"IA_LOG_LEVELL": "DEBUG"}) == ("IA_LOG_LEVELL",)


def test_check_environment_refuses_a_misspelt_setting() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        check_environment({"IA_LLM_MODLE": "test/fake-model"})

    assert "IA_LLM_MODLE" in str(excinfo.value)
    assert excinfo.value.details["unknown"] == ["IA_LLM_MODLE"]

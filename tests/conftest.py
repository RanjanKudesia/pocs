"""Session-wide test setup: a hermetic environment, established before app import."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Set before any test module imports `interview_agent.main`, which builds a module-level
# app and therefore reads settings at import time. `.env` is deliberately ignored so a
# developer's local file can never change what the suite sees.
os.environ.setdefault("IA_ENVIRONMENT", "test")
os.environ.setdefault("IA_LLM_MODEL", "test/fake-model")

TEST_ENV_KEYS = ("IA_ENVIRONMENT", "IA_LLM_MODEL")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every IA_ variable so a test can construct Settings from scratch."""
    for key in list(os.environ):
        if key.startswith("IA_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def repo_root() -> Path:
    """Absolute path to the repository root."""
    return Path(__file__).resolve().parent.parent

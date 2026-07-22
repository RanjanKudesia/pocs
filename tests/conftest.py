"""Session-wide test setup: a hermetic environment, established before app import."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.core.graph_mapping import build_initial_state
from interview_agent.domain.session import SessionState
from interview_agent.ports.graph_source import RawGraph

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


REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "fixtures"
GOLDEN_DIR = REPO_ROOT / "tests" / "golden"

FIXTURE_CATEGORY_ID = "beverages"


@pytest.fixture
def repo_root() -> Path:
    """Absolute path to the repository root."""
    return REPO_ROOT


@pytest.fixture
def graph_source() -> FixtureGraphSource:
    """The static JSON 2 fixture, served through the port's adapter."""
    return FixtureGraphSource(FIXTURES_DIR / "json2_relationship_graph.json")


@pytest.fixture
def raw_graph(graph_source: FixtureGraphSource) -> RawGraph:
    """JSON 2 exactly as upstream would hand it over."""
    return graph_source.load(FIXTURE_CATEGORY_ID)


@pytest.fixture
def beverages_state(raw_graph: RawGraph) -> SessionState:
    """The session's starting understanding, mapped from the fixture."""
    return build_initial_state(FIXTURE_CATEGORY_ID, raw_graph)

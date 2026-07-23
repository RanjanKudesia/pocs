"""Session-wide test setup: a hermetic environment, established before app import."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from interview_agent.adapters.card_fixture import StorageCardSink
from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.adapters.graph_patch_fixture import StorageGraphPatchSink
from interview_agent.agent.deps import TurnDeps
from interview_agent.api.runtime import Runtime
from interview_agent.core.commit import CommitEngine
from interview_agent.core.coverage_policy import seed_questions
from interview_agent.core.data_mapping import WorkbookData, build_workbook_data
from interview_agent.core.graph_mapping import build_initial_state
from interview_agent.core.lookup import LookupService
from interview_agent.core.validation.data import DataChecks
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import NoteDelta
from interview_agent.domain.notes import NoteState
from interview_agent.domain.session import Session, SessionState
from interview_agent.main import create_app
from interview_agent.ports.data_source import RawData
from interview_agent.ports.graph_source import RawGraph
from interview_agent.session.registry import SessionRegistry
from interview_agent.session.working_copy import WorkingCopy
from interview_agent.settings import Settings
from tests.fakes.fake_clock import FakeClock
from tests.fakes.fake_llm import FakeLLM
from tests.fakes.fake_storage import FakeStorage

# The suite never reads a developer's `.env`; every Settings it builds is explicit or
# comes from here.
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


@pytest.fixture
def data_source() -> FixtureDataSource:
    """The static JSON 1 fixture, served through the port's adapter."""
    return FixtureDataSource(FIXTURES_DIR / "json1_extraction.json")


@pytest.fixture
def raw_data(data_source: FixtureDataSource) -> RawData:
    """JSON 1 exactly as upstream would hand it over."""
    return data_source.load(FIXTURE_CATEGORY_ID)


@pytest.fixture
def workbook(data_source: FixtureDataSource) -> WorkbookData:
    """The fixture workbook, mapped into its queryable form."""
    return build_workbook_data(FIXTURE_CATEGORY_ID, data_source.load(FIXTURE_CATEGORY_ID))


@pytest.fixture
def checks(workbook: WorkbookData) -> DataChecks:
    """Data checks bound to the fixture workbook."""
    return DataChecks(workbook)


@pytest.fixture
def clock() -> FakeClock:
    """A clock the test drives; nothing in the suite waits on real time."""
    return FakeClock()


@pytest.fixture
def llm() -> FakeLLM:
    """A scripted model. No test in this suite reaches a real one."""
    return FakeLLM()


@pytest.fixture
def storage() -> FakeStorage:
    """In-memory storage that records what it was asked to do."""
    return FakeStorage()


@pytest.fixture
def session(clock: FakeClock) -> Session:
    """A session record for the fixture category."""
    return Session(
        session_id="sess-test",
        category_id=FIXTURE_CATEGORY_ID,
        actor="alex.manager",
        started_at=clock.now(),
    )


@pytest.fixture
def working_copy(session: Session, beverages_state: SessionState) -> WorkingCopy:
    """A fresh working copy holding the fixture's starting understanding."""
    return WorkingCopy(session, beverages_state)


@pytest.fixture
def engine(working_copy: WorkingCopy, clock: FakeClock) -> CommitEngine:
    """The single writer, bound to the working copy."""
    return CommitEngine(working_copy, clock)


@pytest.fixture
def registry(storage: FakeStorage, clock: FakeClock) -> SessionRegistry:
    """A registry whose sessions autosave on a two-minute interval."""
    return SessionRegistry(storage, clock, autosave_interval_s=120)


@pytest.fixture
def agenda_state(beverages_state: SessionState, checks: DataChecks) -> SessionState:
    """The fixture state with the agenda a session would start from."""
    return beverages_state.model_copy(update={"questions": seed_questions(beverages_state, checks)})


@pytest.fixture
def deps(
    session: Session,
    agenda_state: SessionState,
    workbook: WorkbookData,
    checks: DataChecks,
    llm: FakeLLM,
    clock: FakeClock,
) -> TurnDeps:
    """Everything one turn needs, with every outside dependency faked."""
    copy = WorkingCopy(session, agenda_state)

    return TurnDeps(
        working_copy=copy,
        engine=CommitEngine(copy, clock),
        lookups=LookupService(workbook),
        checks=checks,
        llm=llm,
        clock=clock,
    )


@pytest.fixture
def card_sink(storage: FakeStorage) -> StorageCardSink:
    """The card sink, writing through the fake storage."""
    return StorageCardSink(storage)


@pytest.fixture
def patch_sink(storage: FakeStorage) -> StorageGraphPatchSink:
    """The sink that hands the manager's corrections back to the graph producer."""
    return StorageGraphPatchSink(storage)


@pytest.fixture
def api_settings() -> Settings:
    """Settings for a test app, pointed at the fixtures this repository ships."""
    return Settings(
        _env_file=None,
        environment="test",
        llm_model="test/fake-model",
        json1_path=FIXTURES_DIR / "json1_extraction.json",
        json2_path=FIXTURES_DIR / "json2_relationship_graph.json",
        card_template_path=FIXTURES_DIR / "model_card.template.json",
    )


@pytest.fixture
def api_runtime(
    storage: FakeStorage,
    clock: FakeClock,
    llm: FakeLLM,
    card_sink: StorageCardSink,
    patch_sink: StorageGraphPatchSink,
    api_settings: Settings,
) -> Runtime:
    """A runtime wired entirely to fakes and the static fixtures."""
    return Runtime(
        settings=api_settings,
        registry=SessionRegistry(
            storage, clock, autosave_interval_s=api_settings.autosave_interval_s
        ),
        graph_source=FixtureGraphSource(FIXTURES_DIR / "json2_relationship_graph.json"),
        data_source=FixtureDataSource(FIXTURES_DIR / "json1_extraction.json"),
        storage=storage,
        card_sink=card_sink,
        patch_sink=patch_sink,
        llm=llm,
        clock=clock,
    )


@pytest.fixture
def client(api_runtime: Runtime, api_settings: Settings) -> Iterator[TestClient]:
    """A client for the whole service, with every outside dependency faked."""
    with TestClient(create_app(api_settings, runtime=api_runtime)) as test_client:
        yield test_client


@pytest.fixture
def slow_llm_client(
    storage: FakeStorage, clock: FakeClock, card_sink: StorageCardSink, api_settings: Settings
) -> Iterator[TestClient]:
    """A client whose model takes a moment, so ordering can be observed."""
    runtime = Runtime(
        settings=api_settings,
        registry=SessionRegistry(
            storage, clock, autosave_interval_s=api_settings.autosave_interval_s
        ),
        graph_source=FixtureGraphSource(FIXTURES_DIR / "json2_relationship_graph.json"),
        data_source=FixtureDataSource(FIXTURES_DIR / "json1_extraction.json"),
        storage=storage,
        card_sink=card_sink,
        llm=FakeLLM(delay=0.2),
        clock=clock,
    )

    with TestClient(create_app(api_settings, runtime=runtime)) as test_client:
        yield test_client


def edit_text(state: SessionState, anchor: Anchor, text: str) -> NoteDelta:
    """Build the delta that rewrites one line's text, leaving everything else alone."""
    before = state.note_for(anchor)
    assert before is not None, f"no note at {anchor}"

    return NoteDelta(anchor=anchor, before=before, after=before.model_copy(update={"text": text}))


def confirm(state: SessionState, anchor: Anchor) -> NoteDelta:
    """Build the delta that marks one line confirmed."""
    before = state.note_for(anchor)
    assert before is not None, f"no note at {anchor}"

    return NoteDelta(anchor=anchor, before=before, after=before.with_state(NoteState.CONFIRMED))

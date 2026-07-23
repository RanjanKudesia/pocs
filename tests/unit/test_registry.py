"""One session per category, started deliberately, never resumed."""

from __future__ import annotations

import pytest

from interview_agent.domain.session import SessionState, SessionStatus
from interview_agent.errors import SessionAlreadyActiveError, SessionNotFoundError
from interview_agent.session.registry import SessionRegistry
from tests.fakes.fake_storage import FakeStorage


def _other_category(state: SessionState) -> SessionState:
    return state.model_copy(update={"category_id": "confectionery", "category_name": "Sweets"})


def test_create_returns_an_active_session(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    active = registry.create(beverages_state, actor="alex.manager")

    assert active.session.status is SessionStatus.ACTIVE
    assert active.session.category_id == "beverages"
    assert active.session.actor == "alex.manager"
    assert active.working_copy.state.notes == beverages_state.notes
    assert active.working_copy.state.questions, "the agenda is seeded at session start"
    assert len(registry) == 1


def test_registry_rejects_second_session_for_same_category(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    first = registry.create(beverages_state, actor="alex.manager")

    with pytest.raises(SessionAlreadyActiveError) as excinfo:
        registry.create(beverages_state, actor="sam.manager")

    assert excinfo.value.details["session_id"] == first.session_id
    assert len(registry) == 1


def test_registry_isolates_sessions_across_categories(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    beverages = registry.create(beverages_state, actor="alex.manager")
    sweets = registry.create(_other_category(beverages_state), actor="sam.manager")

    assert beverages.session_id != sweets.session_id
    assert registry.get(beverages.session_id) is beverages
    assert registry.get(sweets.session_id) is sweets
    assert len(registry) == 2


def test_each_session_gets_its_own_working_copy(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    beverages = registry.create(beverages_state, actor="alex.manager")
    sweets = registry.create(_other_category(beverages_state), actor="sam.manager")

    assert beverages.working_copy is not sweets.working_copy
    assert beverages.engine.state.category_id == "beverages"
    assert sweets.engine.state.category_id == "confectionery"


def test_get_unknown_session_raises(registry: SessionRegistry) -> None:
    with pytest.raises(SessionNotFoundError):
        registry.get("no-such-session")


def test_get_by_category_finds_the_open_session(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    active = registry.create(beverages_state, actor="alex.manager")

    assert registry.get_by_category("beverages") is active
    assert registry.get_by_category("confectionery") is None


async def test_close_frees_the_category_for_a_new_session(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    first = registry.create(beverages_state, actor="alex.manager")

    await registry.close(first.session_id)
    second = registry.create(beverages_state, actor="alex.manager")

    assert second.session_id != first.session_id
    assert len(registry) == 1


async def test_close_stops_autosave_and_saves_pending_work(
    registry: SessionRegistry, beverages_state: SessionState, storage: FakeStorage
) -> None:
    active = registry.create(beverages_state, actor="alex.manager")
    active.autosave.start()
    active.working_copy.set_session(active.session)

    await registry.close(active.session_id)

    assert active.autosave.running is False
    assert storage.save_count == 1


async def test_close_unknown_session_raises(registry: SessionRegistry) -> None:
    with pytest.raises(SessionNotFoundError):
        await registry.close("no-such-session")


async def test_close_all_empties_the_registry(
    registry: SessionRegistry, beverages_state: SessionState
) -> None:
    registry.create(beverages_state, actor="alex.manager")
    registry.create(_other_category(beverages_state), actor="sam.manager")

    await registry.close_all()

    assert len(registry) == 0
    assert registry.session_ids == ()

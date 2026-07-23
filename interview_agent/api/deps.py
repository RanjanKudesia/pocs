"""Wiring: builds the runtime from settings, and hands it to the routes.

Authentication is out of scope. The actor arrives in a header from an upstream trusted
identity, and :func:`current_actor` is the seam where a real check would go.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header, Request

from interview_agent.adapters.card_fixture import StorageCardSink
from interview_agent.adapters.clock_system import SystemClock
from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.adapters.graph_patch_fixture import StorageGraphPatchSink
from interview_agent.adapters.llm_litellm import LiteLLMClient
from interview_agent.adapters.storage_local import LocalStorage
from interview_agent.api.runtime import Runtime
from interview_agent.session.registry import SessionRegistry
from interview_agent.settings import Settings

ACTOR_HEADER = "X-Actor"
DEFAULT_ACTOR = "unknown"


def build_runtime(settings: Settings) -> Runtime:
    """Assemble the runtime and every adapter this deployment uses."""
    clock = SystemClock()
    storage = LocalStorage(settings.storage_root)

    return Runtime(
        settings=settings,
        registry=SessionRegistry(
            storage,
            clock,
            autosave_interval_s=settings.autosave_interval_s,
            max_notes_removed=settings.blast_radius_max_notes_removed,
            max_proportion_removed=settings.blast_radius_max_proportion,
        ),
        graph_source=FixtureGraphSource(settings.json2_path),
        data_source=FixtureDataSource(settings.json1_path),
        storage=storage,
        card_sink=StorageCardSink(storage),
        patch_sink=StorageGraphPatchSink(storage),
        llm=LiteLLMClient(
            clock,
            model=settings.llm_model,
            timeout_s=settings.llm_timeout_s,
            temperature=settings.llm_temperature,
            base_url=settings.llm_base_url,
            max_attempts=settings.llm_max_attempts,
            backoff_base_s=settings.llm_backoff_base_s,
        ),
        clock=clock,
    )


def get_runtime(request: Request) -> Runtime:
    """The runtime this app is serving."""
    runtime: Runtime = request.app.state.runtime
    return runtime


def current_actor(x_actor: Annotated[str | None, Header()] = None) -> str:
    """Who is speaking.

    Taken on trust from upstream. A real identity check belongs here and nowhere else.
    """
    return x_actor or DEFAULT_ACTOR


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
ActorDep = Annotated[str, Depends(current_actor)]

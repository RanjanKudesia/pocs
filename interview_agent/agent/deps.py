"""What every node needs to do its work, gathered in one place and injected."""

from __future__ import annotations

from dataclasses import dataclass

from interview_agent.core.commit import CommitEngine
from interview_agent.core.lookup import LookupService
from interview_agent.core.validation.data import DataChecks
from interview_agent.ports.clock import ClockPort
from interview_agent.ports.llm import LLMPort
from interview_agent.session.working_copy import WorkingCopy


@dataclass(frozen=True, slots=True)
class TurnDeps:
    """One session's collaborators, held for the length of a turn.

    Nodes are built as closures over this, so each one can be exercised on its own
    with fakes rather than through the whole graph.
    """

    working_copy: WorkingCopy
    engine: CommitEngine
    lookups: LookupService
    checks: DataChecks
    llm: LLMPort
    clock: ClockPort
    max_note_text_chars: int = 600

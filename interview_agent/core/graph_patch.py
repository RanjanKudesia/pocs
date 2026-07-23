"""What one session corrected about the inferred graph, in the graph's own terms.

The card tells the answering agent what things mean. This tells whoever produced the
relationship graph where their inference was wrong, so the next workbook starts from a
better guess. Same source — the change log — read for a different reader.

Only the manager's own decisions appear. Seeding and system entries are ours, not
corrections of anything, and including them would teach the wrong lesson.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from interview_agent.core.graph_mapping import upstream_path
from interview_agent.domain.anchors import Anchor
from interview_agent.domain.changes import Change, ChangeLog, ChangeOrigin, NoteDelta
from interview_agent.domain.session import SessionState

MANAGER_ORIGINS = frozenset({ChangeOrigin.CHAT, ChangeOrigin.DIRECT_EDIT})


class PatchEntry(BaseModel, frozen=True):
    """One correction, addressed both our way and the graph's way."""

    anchor: str
    upstream_path: str | None = Field(
        default=None, description="Where in the graph this came from; None if we added it."
    )
    inferred: str | None = Field(default=None, description="What the graph guessed.")
    agreed: str | None = Field(default=None, description="What the manager settled on.")
    state: str
    decided_by: str
    at: datetime
    seq: int
    turn_id: str | None = None
    reason: str = ""
    overrode_evidence: str | None = Field(
        default=None,
        description="What the workbook said, where the manager decided against it.",
    )


class GraphPatch(BaseModel, frozen=True):
    """Everything one session corrected, oldest first."""

    category_id: str
    session_id: str
    created_at: datetime
    entries: tuple[PatchEntry, ...] = ()

    def corrections(self) -> tuple[PatchEntry, ...]:
        """Only the entries where the manager's wording differs from the guess."""
        return tuple(entry for entry in self.entries if entry.inferred != entry.agreed)

    def additions(self) -> tuple[PatchEntry, ...]:
        """Lines the manager added that the graph never proposed."""
        return tuple(entry for entry in self.entries if entry.upstream_path is None)


def build_patch(
    state: SessionState,
    log: ChangeLog,
    *,
    session_id: str,
    created_at: datetime,
) -> GraphPatch:
    """Read the change log as a set of corrections to the upstream graph.

    The last decision on a line wins, so a manager who corrected themselves twice
    produces one entry, not three.
    """
    latest: dict[str, PatchEntry] = {}
    first_seen: dict[str, str | None] = {}

    for change in log.entries:
        if change.origin not in MANAGER_ORIGINS or change.seq is None:
            continue

        for delta in change.deltas:
            anchor = str(delta.anchor)
            if anchor not in first_seen:
                first_seen[anchor] = delta.before.text if delta.before else None

            latest[anchor] = _entry(change, delta.anchor, first_seen[anchor], delta)

    return GraphPatch(
        category_id=state.category_id,
        session_id=session_id,
        created_at=created_at,
        entries=tuple(latest[anchor] for anchor in sorted(latest)),
    )


def _entry(change: Change, anchor: Anchor, inferred: str | None, delta: NoteDelta) -> PatchEntry:
    after = delta.after

    return PatchEntry(
        anchor=str(anchor),
        upstream_path=upstream_path(anchor),
        inferred=inferred,
        agreed=after.text if after is not None else None,
        state=str(after.state) if after is not None else "removed",
        decided_by=change.actor,
        at=change.created_at,
        seq=change.seq or 0,
        turn_id=change.turn_id,
        reason=change.override_reason or change.reason,
        overrode_evidence=(
            change.overridden_evidence.summary if change.overridden_evidence else None
        ),
    )

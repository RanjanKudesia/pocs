"""Session store contract.

Two implementations: MemorySessionStore (dev default, tests) and
DynamoSessionStore (the real one). Both enforce the same invariants:

- optimistic locking: every draft mutation is conditional on the expected
  revision (PLAN.md 4.4);
- idempotency: checkpoints and reports accept an idempotency key and return
  the original result on a retry (PLAN.md 4.5);
- append-only audit: patches are never rewritten or deleted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from refinement.engine.model import AppliedPatch, Draft, Json

CardRef = int | Literal["draft"]


@dataclass(frozen=True)
class SessionMeta:
    session_id: str
    category: str
    created_at: datetime
    version_count: int
    draft_revision: int
    patch_count: int
    report_count: int
    message_count: int


@dataclass(frozen=True)
class VersionInfo:
    version: int
    created_at: datetime


class StoreError(Exception):
    """Base class for store errors."""


class SessionNotFound(StoreError):
    pass


class SessionAlreadyExists(StoreError):
    pass


class VersionNotFound(StoreError):
    pass


class ReportNotFound(StoreError):
    pass


class RevisionConflict(StoreError):
    """The draft moved under us: expected revision did not match (PLAN.md 4.4)."""


class SessionStore(Protocol):
    async def create_session(
        self,
        *,
        session_id: str,
        category: str,
        model_card: Json,
        category_data: Json,
        report: Json,
        now: datetime,
    ) -> SessionMeta: ...

    async def list_sessions(self) -> list[SessionMeta]: ...

    async def get_meta(self, session_id: str) -> SessionMeta: ...

    async def get_card(self, session_id: str, ref: CardRef) -> Json: ...

    async def get_category_data(self, session_id: str) -> Json: ...

    async def put_category_data(self, session_id: str, data: Json) -> None:
        """Replace the category data wholesale.

        PHASE 2 primitive (PLAN.md 9): data refinement is not enabled yet --
        no API or agent path calls this. It exists so phase 2 can build
        drafts/versions for data on the same store without a migration.
        """
        ...

    async def get_draft(self, session_id: str) -> Draft: ...

    async def record_patch(
        self, session_id: str, draft: Draft, patch: AppliedPatch, *, expected_revision: int
    ) -> None:
        """Persist a post-apply draft + its audit record, conditionally.

        `draft` is the state AFTER the patch (revision == expected_revision+1).
        Raises RevisionConflict if the stored draft is not at expected_revision.
        """
        ...

    async def create_checkpoint(
        self, session_id: str, *, idempotency_key: str | None, now: datetime
    ) -> tuple[int, Json]:
        """Freeze the draft as the next version; returns (version, card)."""
        ...

    async def list_versions(self, session_id: str) -> list[VersionInfo]: ...

    async def add_report(
        self, session_id: str, report: Json, *, idempotency_key: str | None, now: datetime
    ) -> int: ...

    async def get_report(self, session_id: str, n: int | Literal["latest"]) -> Json: ...

    async def list_patches(self, session_id: str) -> list[AppliedPatch]: ...

    async def append_message(self, session_id: str, message: Json, *, now: datetime) -> int:
        """Persist one chat message (opaque JSON body); returns its seq."""
        ...

    async def list_messages(self, session_id: str) -> list[Json]:
        """Chat history in order; each entry carries seq/created_at/body."""
        ...

    async def get_agent_state(self, session_id: str) -> Json:
        """Agent scratch state (pending proposal, item tracking, metrics). {} if unset.

        Written only inside a held turn lock (PLAN.md 4.4), so the write is
        unconditional by design.
        """
        ...

    async def put_agent_state(self, session_id: str, state: Json) -> None: ...

    async def ping(self) -> None: ...

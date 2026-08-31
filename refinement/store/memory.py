"""In-memory store: dev default and the reference implementation for tests.

Mirrors DynamoSessionStore's semantics exactly -- same conditional-write and
idempotency behavior -- so the shared test suite runs against both.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from refinement.engine.model import AppliedPatch, Draft, Json
from refinement.store.base import (
    CardRef,
    ReportNotFound,
    RevisionConflict,
    SessionAlreadyExists,
    SessionMeta,
    SessionNotFound,
    VersionInfo,
    VersionNotFound,
)


@dataclass
class _Session:
    meta: SessionMeta
    draft: Draft
    category_data: Json
    versions: dict[int, tuple[Json, datetime]] = field(default_factory=dict)
    patches: list[AppliedPatch] = field(default_factory=list)
    reports: dict[int, Json] = field(default_factory=dict)
    idempotency: dict[str, Json] = field(default_factory=dict)
    messages: list[Json] = field(default_factory=list)
    agent_state: Json = field(default_factory=dict)


class MemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, _Session] = {}

    def _get(self, session_id: str) -> _Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise SessionNotFound(session_id) from None

    async def create_session(
        self,
        *,
        session_id: str,
        category: str,
        model_card: Json,
        category_data: Json,
        report: Json,
        now: datetime,
    ) -> SessionMeta:
        if session_id in self._sessions:
            raise SessionAlreadyExists(session_id)
        meta = SessionMeta(
            session_id=session_id,
            category=category,
            created_at=now,
            version_count=1,
            draft_revision=1,
            patch_count=0,
            report_count=1,
            message_count=0,
        )
        card = copy.deepcopy(model_card)
        self._sessions[session_id] = _Session(
            meta=meta,
            draft=Draft(base_version=1, card=card, patches=(), revision=1),
            category_data=copy.deepcopy(category_data),
            versions={1: (copy.deepcopy(card), now)},
            reports={1: copy.deepcopy(report)},
        )
        return meta

    async def list_sessions(self) -> list[SessionMeta]:
        return [s.meta for s in self._sessions.values()]

    async def get_meta(self, session_id: str) -> SessionMeta:
        return self._get(session_id).meta

    async def get_card(self, session_id: str, ref: CardRef) -> Json:
        s = self._get(session_id)
        if ref == "draft":
            return copy.deepcopy(s.draft.card)
        if ref not in s.versions:
            raise VersionNotFound(f"session {session_id} has no version {ref}")
        return copy.deepcopy(s.versions[ref][0])

    async def get_category_data(self, session_id: str) -> Json:
        return copy.deepcopy(self._get(session_id).category_data)

    async def put_category_data(self, session_id: str, data: Json) -> None:
        # phase-2 primitive; see SessionStore.put_category_data
        self._get(session_id).category_data = copy.deepcopy(data)

    async def get_draft(self, session_id: str) -> Draft:
        return copy.deepcopy(self._get(session_id).draft)

    async def record_patch(
        self, session_id: str, draft: Draft, patch: AppliedPatch, *, expected_revision: int
    ) -> None:
        s = self._get(session_id)
        if s.draft.revision != expected_revision:
            raise RevisionConflict(
                f"expected revision {expected_revision}, store has {s.draft.revision}"
            )
        s.draft = copy.deepcopy(draft)
        s.patches.append(copy.deepcopy(patch))
        s.meta = replace(s.meta, draft_revision=draft.revision, patch_count=patch.seq)

    async def create_checkpoint(
        self, session_id: str, *, idempotency_key: str | None, now: datetime
    ) -> tuple[int, Json]:
        s = self._get(session_id)
        if idempotency_key is not None:
            hit = s.idempotency.get(f"checkpoint:{idempotency_key}")
            if hit is not None:
                version = int(hit)
                return version, copy.deepcopy(s.versions[version][0])
        version = s.meta.version_count + 1
        card = copy.deepcopy(s.draft.card)
        s.versions[version] = (card, now)
        s.draft = Draft(
            base_version=version,
            card=copy.deepcopy(card),
            patches=(),
            revision=s.draft.revision + 1,
        )
        s.meta = replace(s.meta, version_count=version, draft_revision=s.draft.revision)
        if idempotency_key is not None:
            s.idempotency[f"checkpoint:{idempotency_key}"] = version
        return version, copy.deepcopy(card)

    async def list_versions(self, session_id: str) -> list[VersionInfo]:
        s = self._get(session_id)
        return [VersionInfo(version=n, created_at=at) for n, (_, at) in sorted(s.versions.items())]

    async def add_report(
        self, session_id: str, report: Json, *, idempotency_key: str | None, now: datetime
    ) -> int:
        s = self._get(session_id)
        if idempotency_key is not None:
            hit = s.idempotency.get(f"report:{idempotency_key}")
            if hit is not None:
                return int(hit)
        n = s.meta.report_count + 1
        s.reports[n] = copy.deepcopy(report)
        s.meta = replace(s.meta, report_count=n)
        if idempotency_key is not None:
            s.idempotency[f"report:{idempotency_key}"] = n
        return n

    async def get_report(self, session_id: str, n: int | Literal["latest"]) -> Json:
        s = self._get(session_id)
        key = s.meta.report_count if n == "latest" else n
        if key not in s.reports:
            raise ReportNotFound(f"session {session_id} has no report {n}")
        return copy.deepcopy(s.reports[key])

    async def list_patches(self, session_id: str) -> list[AppliedPatch]:
        return list(self._get(session_id).patches)

    async def append_message(self, session_id: str, message: Json, *, now: datetime) -> int:
        s = self._get(session_id)
        seq = s.meta.message_count + 1
        s.messages.append(
            {"seq": seq, "created_at": now.isoformat(), "body": copy.deepcopy(message)}
        )
        s.meta = replace(s.meta, message_count=seq)
        return seq

    async def list_messages(self, session_id: str) -> list[Json]:
        return copy.deepcopy(self._get(session_id).messages)

    async def get_agent_state(self, session_id: str) -> Json:
        return copy.deepcopy(self._get(session_id).agent_state)

    async def put_agent_state(self, session_id: str, state: Json) -> None:
        self._get(session_id).agent_state = copy.deepcopy(state)

    async def ping(self) -> None:
        return None

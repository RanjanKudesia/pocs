"""Request/response models for the REST surface (PLAN.md 7.1)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, JsonValue

from refinement.store.base import SessionMeta


class CreateSessionRequest(BaseModel):
    category: str = Field(min_length=1, max_length=200)
    model_card: JsonValue
    category_data: JsonValue
    report: JsonValue


class SessionSummary(BaseModel):
    session_id: str
    category: str
    created_at: datetime
    version_count: int
    draft_revision: int
    patch_count: int
    report_count: int
    message_count: int

    @classmethod
    def from_meta(cls, meta: SessionMeta) -> SessionSummary:
        return cls(
            session_id=meta.session_id,
            category=meta.category,
            created_at=meta.created_at,
            version_count=meta.version_count,
            draft_revision=meta.draft_revision,
            patch_count=meta.patch_count,
            report_count=meta.report_count,
            message_count=meta.message_count,
        )


class CreateSessionResponse(BaseModel):
    session_id: str
    version: int
    created_at: datetime


class CardResponse(BaseModel):
    ref: str
    card: JsonValue


class CheckpointResponse(BaseModel):
    version: int
    card: JsonValue


class ReportAccepted(BaseModel):
    report: int


class VersionEntry(BaseModel):
    version: int
    created_at: datetime


class DiffResponse(BaseModel):
    from_ref: str
    to_ref: str
    ops: list[JsonValue]


class PatchEntry(BaseModel):
    seq: int
    kind: str
    ops: list[JsonValue]
    rationale: str
    source_message_id: str | None
    created_at: datetime


class ErrorBody(BaseModel):
    error: str
    detail: str | None = None

"""FastAPI app: the REST surface (PLAN.md 7.1).

Patches are deliberately NOT exposed as a write endpoint: the only actor that
mutates the card is the agent, over the WebSocket turn loop (phase 3/4). REST
is session lifecycle + reads + the two FE-driven writes (report, checkpoint),
both idempotent (PLAN.md 4.5).
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal, cast

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse
from pydantic import JsonValue

from refinement.adapter import OpaqueJsonAdapter
from refinement.agent.service import TurnService
from refinement.api.locks import SessionLocks, TurnInProgress
from refinement.api.schemas import (
    CardResponse,
    CheckpointResponse,
    CreateSessionRequest,
    CreateSessionResponse,
    DiffResponse,
    PatchEntry,
    ReportAccepted,
    SessionSummary,
    VersionEntry,
)
from refinement.api.ws import ConnectionRegistry, handle_ws
from refinement.config import Settings
from refinement.engine import diff as engine_diff
from refinement.engine.model import Json
from refinement.llm.client import LlmClient, UnconfiguredLlm
from refinement.store.base import (
    CardRef,
    ReportNotFound,
    SessionNotFound,
    SessionStore,
    VersionNotFound,
)

IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_ref(raw: str) -> CardRef:
    if raw == "draft":
        return "draft"
    try:
        n = int(raw)
    except ValueError:
        raise HTTPException(
            status_code=422, detail=f"version must be 'draft' or a positive integer, got {raw!r}"
        ) from None
    if n < 1:
        raise HTTPException(status_code=422, detail="version numbers start at 1")
    return n


def create_app(
    store: SessionStore,
    settings: Settings,
    locks: SessionLocks | None = None,
    llm: LlmClient | None = None,
) -> FastAPI:
    app = FastAPI(title="refinement-service", version="0.1.0")
    app.state.store = store
    app.state.settings = settings
    app.state.locks = locks or SessionLocks()
    app.state.registry = ConnectionRegistry()
    app.state.turn_service = TurnService(
        store,
        llm if llm is not None else UnconfiguredLlm(),
        OpaqueJsonAdapter(),
        escalate_after=settings.escalate_after,
        history_limit=settings.history_limit,
        draft_retries=settings.draft_retries,
    )

    def get_store() -> SessionStore:
        return store

    Store = Annotated[SessionStore, Depends(get_store)]

    def check_size(document: Json, name: str) -> None:
        size = len(json.dumps(document).encode())
        if size > settings.max_document_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"{name} is {size} bytes; limit is {settings.max_document_bytes}",
            )

    # ----------------------------------------------------------- error mapping

    @app.exception_handler(SessionNotFound)
    async def _session_404(_: Request, exc: SessionNotFound) -> JSONResponse:
        return JSONResponse(
            status_code=404, content={"error": "session_not_found", "detail": str(exc)}
        )

    @app.exception_handler(VersionNotFound)
    async def _version_404(_: Request, exc: VersionNotFound) -> JSONResponse:
        return JSONResponse(
            status_code=404, content={"error": "version_not_found", "detail": str(exc)}
        )

    @app.exception_handler(ReportNotFound)
    async def _report_404(_: Request, exc: ReportNotFound) -> JSONResponse:
        return JSONResponse(
            status_code=404, content={"error": "report_not_found", "detail": str(exc)}
        )

    @app.exception_handler(TurnInProgress)
    async def _turn_409(_: Request, exc: TurnInProgress) -> JSONResponse:
        return JSONResponse(
            status_code=409, content={"error": "turn_in_progress", "detail": str(exc)}
        )

    # ---------------------------------------------------------------- sessions

    @app.post("/sessions", status_code=201, response_model=CreateSessionResponse)
    async def create_session(body: CreateSessionRequest, store: Store) -> CreateSessionResponse:
        check_size(body.model_card, "model_card")
        check_size(body.category_data, "category_data")
        check_size(body.report, "report")
        now = _now()
        session_id = uuid.uuid4().hex
        meta = await store.create_session(
            session_id=session_id,
            category=body.category,
            model_card=body.model_card,
            category_data=body.category_data,
            report=body.report,
            now=now,
        )
        return CreateSessionResponse(
            session_id=meta.session_id, version=1, created_at=meta.created_at
        )

    @app.get("/sessions", response_model=list[SessionSummary])
    async def list_sessions(store: Store) -> list[SessionSummary]:
        return [SessionSummary.from_meta(m) for m in await store.list_sessions()]

    @app.get("/sessions/{session_id}", response_model=SessionSummary)
    async def get_session(session_id: str, store: Store) -> SessionSummary:
        return SessionSummary.from_meta(await store.get_meta(session_id))

    # -------------------------------------------------------------------- card

    @app.get("/sessions/{session_id}/card", response_model=CardResponse)
    async def get_card(
        session_id: str, store: Store, version: str = Query(default="draft")
    ) -> CardResponse:
        ref = _parse_ref(version)
        card = await store.get_card(session_id, ref)
        return CardResponse(ref=str(ref), card=card)

    @app.get("/sessions/{session_id}/versions", response_model=list[VersionEntry])
    async def list_versions(session_id: str, store: Store) -> list[VersionEntry]:
        return [
            VersionEntry(version=v.version, created_at=v.created_at)
            for v in await store.list_versions(session_id)
        ]

    @app.get("/sessions/{session_id}/diff", response_model=DiffResponse)
    async def get_diff(
        session_id: str,
        store: Store,
        from_ref: str = Query(alias="from"),
        to_ref: str = Query(alias="to", default="draft"),
    ) -> DiffResponse:
        a = await store.get_card(session_id, _parse_ref(from_ref))
        b = await store.get_card(session_id, _parse_ref(to_ref))
        return DiffResponse(
            from_ref=from_ref, to_ref=to_ref, ops=cast(list[JsonValue], engine_diff(a, b))
        )

    @app.get("/sessions/{session_id}/patches", response_model=list[PatchEntry])
    async def list_patches(session_id: str, store: Store) -> list[PatchEntry]:
        return [
            PatchEntry(
                seq=p.seq,
                kind=p.kind,
                ops=cast(list[JsonValue], p.ops),
                rationale=p.rationale,
                source_message_id=p.source_message_id,
                created_at=p.created_at,
            )
            for p in await store.list_patches(session_id)
        ]

    @app.get("/sessions/{session_id}/data")
    async def get_category_data(session_id: str, store: Store) -> JSONResponse:
        # read-only in phase 1; data-write endpoints arrive with phase 2 (HANDOFF.md)
        return JSONResponse(content=await store.get_category_data(session_id))

    @app.get("/sessions/{session_id}/messages")
    async def list_messages(session_id: str, store: Store) -> JSONResponse:
        return JSONResponse(content=await store.list_messages(session_id))

    # ------------------------------------------------- checkpoints and reports

    @app.post(
        "/sessions/{session_id}/checkpoints",
        status_code=201,
        response_model=CheckpointResponse,
    )
    async def create_checkpoint(
        session_id: str, store: Store, idempotency_key: IdempotencyKey = None
    ) -> CheckpointResponse:
        await store.get_meta(session_id)  # 404 before waiting on the lock
        locks: SessionLocks = app.state.locks
        async with locks.acquire(session_id, timeout=settings.checkpoint_lock_timeout_s):
            version, card = await store.create_checkpoint(
                session_id, idempotency_key=idempotency_key, now=_now()
            )
        registry: ConnectionRegistry = app.state.registry
        await registry.broadcast(session_id, {"type": "checkpoint_created", "version": version})
        return CheckpointResponse(version=version, card=card)

    @app.post("/sessions/{session_id}/report", status_code=202, response_model=ReportAccepted)
    async def add_report(
        session_id: str,
        body: dict[str, Json] | list[Json],
        store: Store,
        idempotency_key: IdempotencyKey = None,
    ) -> ReportAccepted:
        check_size(body, "report")
        await store.get_meta(session_id)
        n = await store.add_report(session_id, body, idempotency_key=idempotency_key, now=_now())
        registry: ConnectionRegistry = app.state.registry
        await registry.broadcast(session_id, {"type": "report_received", "report": n})
        return ReportAccepted(report=n)

    @app.get("/sessions/{session_id}/report", response_model=None)
    async def get_report(
        session_id: str, store: Store, n: str = Query(default="latest")
    ) -> Response:
        if n == "latest":
            which: int | Literal["latest"] = "latest"
        else:
            try:
                which = int(n)
            except ValueError:
                raise HTTPException(
                    status_code=422,
                    detail=f"report n must be 'latest' or a positive integer, got {n!r}",
                ) from None
        report = await store.get_report(session_id, which)
        return JSONResponse(content=report)

    # --------------------------------------------------------------- websocket

    @app.websocket("/sessions/{session_id}/ws")
    async def session_ws(ws: WebSocket, session_id: str) -> None:
        await handle_ws(
            ws,
            session_id,
            store=store,
            service=app.state.turn_service,
            locks=app.state.locks,
            registry=app.state.registry,
            max_message_chars=settings.max_message_chars,
        )

    # ------------------------------------------------------------------ health

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(store: Store) -> dict[str, str]:
        try:
            await store.ping()
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"store unavailable: {exc}") from exc
        return {"status": "ready"}

    return app

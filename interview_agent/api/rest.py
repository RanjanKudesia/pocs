"""Session lifecycle over HTTP. Routes parse, delegate and serialise; nothing more."""

from __future__ import annotations

from fastapi import APIRouter, status

from interview_agent.api.deps import ActorDep, RuntimeDep
from interview_agent.api.runtime import SessionRuntime
from interview_agent.api.schemas import (
    CardResponse,
    CategoryListResponse,
    CategoryResponse,
    ChangeLogResponse,
    ChangeResponse,
    CoverageCountsResponse,
    CoverageResponse,
    CreateSessionRequest,
    CreateSessionResponse,
    DocumentResponse,
    QuestionResponse,
    SavedResponse,
    SessionResponse,
    TranscriptResponse,
    UtteranceResponse,
)
from interview_agent.core.coverage_policy import CoverageCounts, coverage, next_question
from interview_agent.core.renderer import render
from interview_agent.domain.changes import Change
from interview_agent.domain.questions import Question
from interview_agent.domain.transcript import Utterance
from interview_agent.errors import SessionNotFinishableError

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", summary="List what can be interviewed")
async def list_categories(runtime: RuntimeDep) -> CategoryListResponse:
    """Every category this deployment can interview, and any session already open."""
    return CategoryListResponse(
        categories=tuple(
            CategoryResponse(
                category_id=summary.category_id,
                name=summary.name,
                session_id=open_on.session_id if open_on else None,
                status=open_on.active.session.status if open_on else None,
            )
            for summary, open_on in runtime.categories()
        )
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Start a session",
    responses={409: {"description": "That category already has a session open."}},
)
async def create_session(
    body: CreateSessionRequest, runtime: RuntimeDep, actor: ActorDep
) -> CreateSessionResponse:
    """Start a session: load the upstream artifacts, seed the agenda, draw the notes."""
    session = runtime.start(body.category_id, actor=actor)

    return CreateSessionResponse(
        session=_session(session), document=render(session.active.working_copy.state)
    )


@router.get(
    "/{session_id}",
    summary="Read a session",
    responses={404: {"description": "No session with that id is running."}},
)
async def get_session(session_id: str, runtime: RuntimeDep) -> SessionResponse:
    """Where the session has got to."""
    return _session(runtime.get(session_id))


@router.get(
    "/{session_id}/document",
    summary="Read the notes",
    responses={404: {"description": "No session with that id is running."}},
)
async def get_document(session_id: str, runtime: RuntimeDep) -> DocumentResponse:
    """The notes, exactly as the renderer produces them."""
    session = runtime.get(session_id)

    return DocumentResponse(
        seq=session.active.working_copy.log.last_seq,
        document=render(session.active.working_copy.state),
    )


@router.get(
    "/{session_id}/changes",
    summary="Read the change log",
    responses={404: {"description": "No session with that id is running."}},
)
async def get_changes(session_id: str, runtime: RuntimeDep) -> ChangeLogResponse:
    """Everything that has happened, oldest first."""
    log = runtime.get(session_id).active.working_copy.log

    return ChangeLogResponse(
        seq=log.last_seq, changes=tuple(_change(entry) for entry in log.entries)
    )


@router.get(
    "/{session_id}/transcript",
    summary="Read the conversation",
    responses={404: {"description": "No session with that id is running."}},
)
async def get_transcript(session_id: str, runtime: RuntimeDep) -> TranscriptResponse:
    """Everything said, oldest first, joined to the changes it produced."""
    copy = runtime.get(session_id).active.working_copy

    return TranscriptResponse(
        seq=copy.log.last_seq,
        utterances=tuple(_utterance(said) for said in copy.transcript.entries),
    )


@router.post(
    "/{session_id}/resume",
    summary="Resume a saved session",
    responses={
        404: {"description": "There is no saved session with that id."},
        409: {"description": "It, or its category, is already open."},
    },
)
async def resume_session(session_id: str, runtime: RuntimeDep) -> CreateSessionResponse:
    """Put a saved session back on the air, with its notes and its conversation."""
    session = await runtime.resume(session_id)

    return CreateSessionResponse(
        session=_session(session), document=render(session.active.working_copy.state)
    )


@router.post(
    "/{session_id}/save",
    summary="Save progress",
    responses={404: {"description": "No session with that id is running."}},
)
async def save_session(session_id: str, runtime: RuntimeDep) -> SavedResponse:
    """Write the working copy now, whether or not it was due."""
    session = runtime.get(session_id)
    await session.active.autosave.save_now()

    copy = session.active.working_copy
    assert copy.last_saved_at is not None  # noqa: S101 — save_now always sets it
    return SavedResponse(saved_at=copy.last_saved_at, seq=copy.log.last_seq)


@router.post(
    "/{session_id}/finish",
    summary="Finish the session",
    responses={
        422: {"description": "Blocking questions are still open; they are listed."},
        404: {"description": "No session with that id is running."},
    },
)
async def finish_session(session_id: str, runtime: RuntimeDep) -> SessionResponse:
    """Mark the session complete and schedule the card. Returns without waiting."""
    session = runtime.get(session_id)
    progress = coverage(session.active.working_copy.state)

    if not progress.can_finish:
        raise SessionNotFinishableError(
            "There are still things we need before this can be finished.",
            details={
                "open": [
                    question.prompt_seed
                    for question in session.active.working_copy.state.questions
                    if question.blocking and not question.resolved
                ]
            },
        )

    return _session(runtime.finish(session_id))


@router.post(
    "/{session_id}/card/rebuild",
    summary="Build the card again",
    responses={
        422: {"description": "That session has not finished, so there is no card to rebuild."},
        404: {"description": "No session with that id is running."},
    },
)
async def rebuild_card(session_id: str, runtime: RuntimeDep) -> CardResponse:
    """Write the card out again, overwriting the version it already has."""
    card = runtime.rebuild_card(session_id).card

    return CardResponse(
        status=card.status,
        version=card.version,
        location=card.location,
        patch_location=card.patch_location,
        error=card.error,
    )


@router.get(
    "/{session_id}/card",
    summary="Read the card build status",
    responses={404: {"description": "No session with that id is running."}},
)
async def get_card(session_id: str, runtime: RuntimeDep) -> CardResponse:
    """Where the card build has got to, and where it went."""
    card = runtime.get(session_id).card

    return CardResponse(
        status=card.status,
        version=card.version,
        location=card.location,
        patch_location=card.patch_location,
        error=card.error,
    )


# --- serialising -----------------------------------------------------------------


def _session(session: SessionRuntime) -> SessionResponse:
    state = session.active.working_copy.state
    record = session.active.session
    question = next_question(state)

    return SessionResponse(
        session_id=record.session_id,
        category_id=record.category_id,
        actor=record.actor,
        status=record.status,
        started_at=record.started_at,
        last_saved_at=session.active.working_copy.last_saved_at,
        seq=session.active.working_copy.log.last_seq,
        coverage=_coverage(session),
        next_question=_question(question) if question else None,
    )


def _coverage(session: SessionRuntime) -> CoverageResponse:
    progress = coverage(session.active.working_copy.state)

    return CoverageResponse(
        blocking=_counts(progress.blocking),
        non_blocking=_counts(progress.non_blocking),
        can_finish=progress.can_finish,
    )


def _counts(counts: CoverageCounts) -> CoverageCountsResponse:
    return CoverageCountsResponse(
        total=counts.total,
        answered=counts.answered,
        deferred=counts.deferred,
        open=counts.open,
        percent_complete=counts.percent_complete,
    )


def _question(question: Question) -> QuestionResponse:
    return QuestionResponse(
        question_id=question.question_id,
        anchor=str(question.anchor),
        kind=str(question.kind),
        prompt_seed=question.prompt_seed,
        priority=question.priority,
        blocking=question.blocking,
    )


def _utterance(said: Utterance) -> UtteranceResponse:
    return UtteranceResponse(
        utterance_id=said.utterance_id,
        turn_id=said.turn_id,
        speaker=str(said.speaker),
        kind=str(said.kind),
        text=said.text,
        at=said.at,
        anchor=str(said.anchor) if said.anchor else None,
        seq=said.seq,
        change_id=said.change_id,
    )


def _change(entry: Change) -> ChangeResponse:
    assert entry.seq is not None  # noqa: S101 — only numbered changes enter the log
    return ChangeResponse(
        change_id=entry.change_id,
        seq=entry.seq,
        origin=str(entry.origin),
        actor=entry.actor,
        created_at=entry.created_at,
        anchors=tuple(str(anchor) for anchor in entry.anchors),
        reason=entry.reason,
        inverse_of=entry.inverse_of,
        override_reason=entry.override_reason,
    )

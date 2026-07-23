"""The wire contract: every request, response and socket message the frontend sees."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from interview_agent.api.runtime import CardStatus
from interview_agent.core.renderer import RenderedDocument
from interview_agent.domain.notes import NoteState
from interview_agent.domain.session import SessionStatus

# --- REST ------------------------------------------------------------------------


class CreateSessionRequest(BaseModel):
    """Start a session for one product category."""

    model_config = {"json_schema_extra": {"examples": [{"category_id": "beverages"}]}}

    category_id: str = Field(min_length=1, examples=["beverages"])


class CategoryResponse(BaseModel):
    """A category that can be interviewed, and whether one is under way."""

    category_id: str
    name: str
    session_id: str | None = None
    status: SessionStatus | None = None


class CategoryListResponse(BaseModel):
    """Everything this deployment can interview."""

    categories: tuple[CategoryResponse, ...] = ()


class CoverageCountsResponse(BaseModel):
    """How far through one class of question the session has got."""

    total: int
    answered: int
    deferred: int
    open: int
    percent_complete: float


class CoverageResponse(BaseModel):
    """Progress, split by what must be settled and what need not be."""

    blocking: CoverageCountsResponse
    non_blocking: CoverageCountsResponse
    can_finish: bool


class QuestionResponse(BaseModel):
    """The question currently on the table."""

    question_id: str
    anchor: str
    kind: str
    prompt_seed: str
    priority: int
    blocking: bool


class SessionResponse(BaseModel):
    """A session's identity and where it has got to."""

    session_id: str
    category_id: str
    actor: str
    status: SessionStatus
    started_at: datetime
    last_saved_at: datetime | None = None
    seq: int = Field(description="The last sequence number committed.")
    coverage: CoverageResponse
    next_question: QuestionResponse | None = None


class CreateSessionResponse(BaseModel):
    """What the frontend needs to draw the screen for the first time."""

    session: SessionResponse
    document: RenderedDocument


class DocumentResponse(BaseModel):
    """The notes pane, with the sequence number it reflects."""

    seq: int
    document: RenderedDocument


class ChangeResponse(BaseModel):
    """One entry of the change log, as the frontend shows it."""

    change_id: str
    seq: int
    origin: str
    actor: str
    created_at: datetime
    anchors: tuple[str, ...]
    reason: str = ""
    inverse_of: str | None = None
    override_reason: str | None = None


class ChangeLogResponse(BaseModel):
    """Everything that has happened, oldest first."""

    seq: int
    changes: tuple[ChangeResponse, ...]


class UtteranceResponse(BaseModel):
    """One thing said, as the frontend replays it."""

    utterance_id: str
    turn_id: str
    speaker: str
    kind: str
    text: str
    at: datetime
    anchor: str | None = None
    seq: int | None = None
    change_id: str | None = None


class TranscriptResponse(BaseModel):
    """Everything said in one session, oldest first."""

    seq: int
    utterances: tuple[UtteranceResponse, ...] = ()


class SavedResponse(BaseModel):
    """When the working copy was last written."""

    saved_at: datetime
    seq: int


class CardResponse(BaseModel):
    """Where the card build has got to."""

    status: CardStatus
    version: int | None = None
    location: str | None = None
    patch_location: str | None = Field(
        default=None,
        description="Where the corrections to the upstream graph were written.",
    )
    error: str | None = None


# --- WebSocket, client to server -------------------------------------------------


class ClientMessage(BaseModel):
    """Free text from the manager."""

    model_config = {
        "json_schema_extra": {
            "examples": [{"type": "message", "client_ref": "c6", "text": "Yes, that is right."}]
        }
    }

    type: Literal["message"]
    client_ref: str
    text: str


class ClientEdit(BaseModel):
    """An edit made straight on the notes."""

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "type": "edit",
                    "client_ref": "c7",
                    "anchor": "weekly_sales.meaning",
                    "value": "Each row is one product, in one shop, for one week.",
                    "state": "confirmed",
                }
            ]
        }
    }

    type: Literal["edit"]
    client_ref: str
    anchor: str
    value: str | None = None
    state: NoteState | None = None


class ClientConfirm(BaseModel):
    """An answer to a proposal that stopped at the confirmation gate."""

    type: Literal["confirm"]
    client_ref: str
    proposal_id: str
    approved: bool
    reason: str | None = None


class ClientUndo(BaseModel):
    """Take back one committed change."""

    type: Literal["undo"]
    client_ref: str
    change_id: str


class ClientDefer(BaseModel):
    """Set a question aside, with the reason it is being set aside."""

    type: Literal["defer"]
    client_ref: str
    question_id: str
    reason: str = Field(
        min_length=1,
        description="Why it is being left. The card carries this, so the gap is explained.",
    )


class ClientPing(BaseModel):
    """Keep the socket alive."""

    type: Literal["ping"]
    client_ref: str | None = None


ClientEnvelope = Annotated[
    ClientMessage | ClientEdit | ClientConfirm | ClientUndo | ClientDefer | ClientPing,
    Field(discriminator="type"),
]


class ClientFrame(BaseModel):
    """Whatever arrived on the socket, before we know which kind it is."""

    frame: ClientEnvelope


# --- WebSocket, server to client -------------------------------------------------


class ServerAck(BaseModel):
    """Sent the moment a message arrives, before any work begins."""

    type: Literal["ack"] = "ack"
    client_ref: str
    status: Literal["received"] = "received"


class ServerBlockUpdate(BaseModel):
    """One line of the notes has changed."""

    type: Literal["block_update"] = "block_update"
    seq: int
    anchor: str
    block: dict[str, Any]
    settled: bool = True


class ServerChat(BaseModel):
    """Something for the conversation pane."""

    type: Literal["chat"] = "chat"
    text: str
    focus_anchor: str | None = None


class ServerProposal(BaseModel):
    """A change waiting for the manager to say yes or no."""

    type: Literal["proposal"] = "proposal"
    client_ref: str
    proposal_id: str
    summary: str
    problems: tuple[str, ...] = ()
    evidence: dict[str, Any] = Field(default_factory=dict)
    requires_confirmation: bool = True


class ServerCoverage(BaseModel):
    """Progress, pushed after anything that could have moved it."""

    type: Literal["coverage"] = "coverage"
    seq: int
    blocking: CoverageCountsResponse
    non_blocking: CoverageCountsResponse
    can_finish: bool
    next_question: QuestionResponse | None = None


class ServerDocument(BaseModel):
    """The whole notes pane. Sent on connect, so a reconnect catches up."""

    type: Literal["document"] = "document"
    seq: int
    document: RenderedDocument


class ServerSaved(BaseModel):
    """The working copy has been written."""

    type: Literal["saved"] = "saved"
    at: datetime
    seq: int


class ServerTranscript(BaseModel):
    """Everything said so far. Sent on connect, so a resumed session reads back."""

    type: Literal["transcript"] = "transcript"
    utterances: tuple[dict[str, Any], ...] = ()


class ServerHeartbeat(BaseModel):
    """Sent when the channel has been quiet, so the client knows we are still here."""

    type: Literal["heartbeat"] = "heartbeat"
    seq: int


class ServerPong(BaseModel):
    """Answer to a ping."""

    type: Literal["pong"] = "pong"
    client_ref: str | None = None


class ServerError(BaseModel):
    """Something went wrong, in the shape every error takes."""

    type: Literal["error"] = "error"
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    client_ref: str | None = None

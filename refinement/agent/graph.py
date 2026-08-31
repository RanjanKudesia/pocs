"""The per-turn LangGraph (PLAN.md 5).

    entry ─┬ user_message ──► intake ─┬ change ────► draft ─┬ ok ──► check ─┬ clean ──► apply
           │                          ├ ambiguous ► clarify ┤              └ conflict ► propose
           │                          └ question ─► respond │
           └ proposal_answer ─────────────────────► draft ──┴ failed ─────► fail

One graph invocation per turn. MCQ "interrupts" end the turn after `propose`;
the answer arrives as a new turn routed straight to `draft` -- pending state
lives in the store's agent_state, so it survives reconnects and restarts.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from refinement.adapter import CardAdapter, oscillation_check, touched_pointers
from refinement.agent import prompts
from refinement.agent.jsonio import LlmProtocolError, ask_json
from refinement.engine import InvalidPatch, dry_run
from refinement.engine.model import AppliedPatch, Json
from refinement.llm.client import LlmClient

Emit = Callable[[dict[str, Json]], Awaitable[None]]


@dataclass
class TurnContext:
    """Everything the nodes need; the graph state stays JSON-serializable."""

    llm: LlmClient
    adapter: CardAdapter
    emit: Emit
    card: Json
    audit: list[AppliedPatch]
    report_summary: str
    data_summary: str
    history: str
    escalations: list[str] = field(default_factory=list)
    draft_retries: int = 2


class TurnState(TypedDict, total=False):
    turn_kind: Literal["user_message", "proposal_answer"]
    request: str
    intent: str
    ops: list[dict[str, Json]]
    ops_summary: str
    conflict_explanation: str
    options: list[dict[str, Json]]
    question: str
    reply: str
    outcome: Literal["applied", "proposed", "answered", "failed"]
    error: str


def _get_at(card: Json, pointer: str) -> Json:
    node = card
    if pointer in ("", "/"):
        return node
    for token in pointer.lstrip("/").split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return None
    return node


def build_turn_graph(ctx: TurnContext) -> CompiledStateGraph[TurnState, None, TurnState, TurnState]:
    card_summary = ctx.adapter.summarize(ctx.card)

    async def intake(state: TurnState) -> TurnState:
        out = await ask_json(
            ctx.llm,
            prompts.intake(
                card_summary, ctx.report_summary, ctx.history, state["request"], ctx.escalations
            ),
        )
        intent = out.get("intent")
        if intent not in ("change", "ambiguous", "question"):
            intent = "question"  # unknown classification degrades to discussion
        return {"intent": cast(str, intent)}

    async def draft(state: TurnState) -> TurnState:
        """LLM drafts ops; dry-run failures are fed back, bounded (PLAN.md 4.5)."""
        feedback: list[str] = []
        card_json = json.dumps(ctx.card, indent=1)
        for _ in range(ctx.draft_retries + 1):
            try:
                out = await ask_json(
                    ctx.llm, prompts.draft(card_json, ctx.history, state["request"], feedback)
                )
            except LlmProtocolError as exc:
                return {"error": str(exc)}
            ops = out.get("ops")
            run = dry_run(ctx.card, ops)
            if run.ok:
                return {
                    "ops": cast(list[dict[str, Json]], ops),
                    "ops_summary": str(out.get("summary", "change applied")),
                }
            feedback.append("; ".join(f"op[{e.index}]: {e.message}" for e in run.errors))
        return {
            "error": "could not produce a valid patch after "
            f"{ctx.draft_retries + 1} attempts; last errors: {feedback[-1]}"
        }

    async def check(state: TurnState) -> TurnState:
        """Layers 2+3 of PLAN.md 5.1: impact scan + oscillation, then LLM verdict."""
        ops = state["ops"]
        warnings = oscillation_check(ctx.audit, ops)
        impacted: dict[str, Json] = {}
        for ptr in touched_pointers(ops):
            for dep in ctx.adapter.dependencies(ctx.card, ptr):
                impacted[dep] = _get_at(ctx.card, dep)
        out = await ask_json(
            ctx.llm,
            prompts.analyze(state["request"], ops, impacted, ctx.report_summary, warnings),
        )
        conflict = bool(out.get("conflict")) or bool(warnings)
        if not conflict:
            return {"conflict_explanation": ""}
        options = [
            o
            for o in cast(list[dict[str, Json]], out.get("options") or [])
            if isinstance(o, dict) and o.get("id") and o.get("label")
        ]
        explanation = str(out.get("explanation", "")) or "; ".join(warnings)
        options.append(
            {
                "id": "proceed",
                "label": "Apply anyway",
                "instruction": f"{state['request']} (the user has seen the conflict warning "
                "and confirmed proceeding)",
            }
        )
        options.append({"id": "cancel", "label": "Cancel this change", "instruction": ""})
        return {
            "conflict_explanation": explanation,
            "question": (
                f"Before I apply this, one thing worth pausing on: {explanation} "
                "How would you like to proceed?"
            ),
            "options": options,
        }

    async def clarify(state: TurnState) -> TurnState:
        out = await ask_json(ctx.llm, prompts.clarify(card_summary, state["request"]))
        options = [
            o
            for o in cast(list[dict[str, Json]], out.get("options") or [])
            if isinstance(o, dict) and o.get("id") and o.get("label")
        ]
        if not options:
            return {"intent": "question"}  # degrade to discussion
        return {"question": str(out.get("question", "Which did you mean?")), "options": options}

    async def apply(state: TurnState) -> TurnState:
        # the service applies + persists; the node just declares the outcome
        return {"outcome": "applied", "reply": state.get("ops_summary", "Change applied.")}

    async def propose(state: TurnState) -> TurnState:
        return {"outcome": "proposed", "reply": state["question"]}

    async def respond(state: TurnState) -> TurnState:
        chunks: list[str] = []
        async for delta in ctx.llm.stream(
            prompts.respond(
                card_summary,
                ctx.data_summary,
                ctx.report_summary,
                ctx.history,
                state["request"],
                ctx.escalations,
            )
        ):
            chunks.append(delta)
            await ctx.emit({"type": "assistant_delta", "text": delta})
        return {"outcome": "answered", "reply": "".join(chunks)}

    async def fail(state: TurnState) -> TurnState:
        return {
            "outcome": "failed",
            "reply": (
                "I tried a few ways to make that change but couldn't get a valid patch "
                f"together — {state['error']}\n\nCould you rephrase what you'd like "
                "changed, or point me at the exact spot in the card?"
            ),
        }

    g: StateGraph[TurnState, None, TurnState, TurnState] = StateGraph(TurnState)
    for name, fn in [
        ("intake", intake),
        ("draft", draft),
        ("check", check),
        ("clarify", clarify),
        ("apply", apply),
        ("propose", propose),
        ("respond", respond),
        ("fail", fail),
    ]:
        g.add_node(name, fn)

    g.add_conditional_edges(
        START,
        lambda s: "draft" if s.get("turn_kind") == "proposal_answer" else "intake",
        {"draft": "draft", "intake": "intake"},
    )
    g.add_conditional_edges(
        "intake",
        lambda s: cast(str, s.get("intent", "question")),
        {"change": "draft", "ambiguous": "clarify", "question": "respond"},
    )
    g.add_conditional_edges(
        "draft",
        lambda s: "fail" if "error" in s else "check",
        {"fail": "fail", "check": "check"},
    )
    g.add_conditional_edges(
        "check",
        lambda s: "propose" if s.get("conflict_explanation") else "apply",
        {"propose": "propose", "apply": "apply"},
    )
    g.add_conditional_edges(
        "clarify",
        lambda s: "respond" if s.get("intent") == "question" else "propose",
        {"respond": "respond", "propose": "propose"},
    )
    for terminal in ("apply", "propose", "respond", "fail"):
        g.add_edge(terminal, END)
    return g.compile()


__all__ = ["Emit", "InvalidPatch", "TurnContext", "TurnState", "build_turn_graph", "uuid"]

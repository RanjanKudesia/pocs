"""TurnService: one turn = load state -> run graph -> persist -> emit.

The caller (WS handler) holds the session's turn lock for the whole call
(PLAN.md 4.4), so agent_state writes are unconditional and record_patch's
expected_revision should never conflict -- if it does, something else wrote
concurrently and the turn fails loudly.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import cast

from refinement.adapter import CardAdapter, extract_report_items
from refinement.agent.graph import Emit, TurnContext, TurnState, build_turn_graph
from refinement.engine import apply_change
from refinement.engine.model import Json
from refinement.llm.client import LlmClient, LlmUnavailable
from refinement.store.base import SessionStore

logger = logging.getLogger("refinement.turn")


def _now() -> datetime:
    return datetime.now(UTC)


class TurnService:
    def __init__(
        self,
        store: SessionStore,
        llm: LlmClient,
        adapter: CardAdapter,
        *,
        escalate_after: int = 3,
        history_limit: int = 10,
        draft_retries: int = 2,
    ) -> None:
        self._store = store
        self._llm = llm
        self._adapter = adapter
        self._escalate_after = escalate_after
        self._history_limit = history_limit
        self._draft_retries = draft_retries

    # ------------------------------------------------------------ public API

    async def run_user_message(self, session_id: str, text: str, emit: Emit) -> None:
        msg_seq = await self._store.append_message(
            session_id, {"role": "user", "text": text}, now=_now()
        )
        await self._run_turn(
            session_id,
            emit,
            turn_kind="user_message",
            request=text,
            source_message_id=f"msg-{msg_seq}",
        )

    async def run_proposal_answer(
        self, session_id: str, proposal_id: str, option_id: str | None, text: str | None, emit: Emit
    ) -> None:
        state = await self._store.get_agent_state(session_id)
        pending = cast(dict[str, Json] | None, state.get("pending_proposal"))
        if pending is None or pending.get("id") != proposal_id:
            await emit(
                {
                    "type": "error",
                    "code": "no_such_proposal",
                    "detail": f"no pending proposal {proposal_id!r}",
                }
            )
            return
        instruction: str | None = None
        chosen_label = ""
        if option_id is not None:
            for opt in cast(list[dict[str, Json]], pending.get("options", [])):
                if opt.get("id") == option_id:
                    instruction = str(opt.get("instruction") or "")
                    chosen_label = str(opt.get("label", option_id))
                    break
            else:
                await emit(
                    {
                        "type": "error",
                        "code": "no_such_option",
                        "detail": f"proposal {proposal_id!r} has no option {option_id!r}",
                    }
                )
                return
        elif text:
            instruction = text
            chosen_label = text
        else:
            await emit(
                {
                    "type": "error",
                    "code": "empty_answer",
                    "detail": "proposal_answer needs option_id or text",
                }
            )
            return

        state.pop("pending_proposal", None)
        await self._store.put_agent_state(session_id, state)
        msg_seq = await self._store.append_message(
            session_id,
            {
                "role": "user",
                "text": chosen_label,
                "proposal_id": proposal_id,
                "option_id": option_id,
            },
            now=_now(),
        )
        if not instruction:  # the cancel option
            reply = "Okay, cancelled — the card is unchanged."
            await emit({"type": "assistant_message", "text": reply})
            await self._store.append_message(
                session_id, {"role": "assistant", "text": reply}, now=_now()
            )
            return
        outcome = await self._run_turn(
            session_id,
            emit,
            turn_kind="proposal_answer",
            request=instruction,
            source_message_id=f"msg-{msg_seq}",
        )
        if outcome == "error":
            # the turn died before doing anything (e.g. LLM down): put the MCQ
            # back so the user's pending decision isn't silently lost
            fresh = await self._store.get_agent_state(session_id)
            fresh["pending_proposal"] = pending
            await self._store.put_agent_state(session_id, fresh)

    # -------------------------------------------------------------- the turn

    async def _run_turn(
        self,
        session_id: str,
        emit: Emit,
        *,
        turn_kind: str,
        request: str,
        source_message_id: str | None = None,
    ) -> str:
        """Returns the turn outcome ("error" when it died before doing anything)."""
        agent_state = await self._store.get_agent_state(session_id)
        await self._track_report(session_id, agent_state, emit)

        draft = await self._store.get_draft(session_id)
        audit = await self._store.list_patches(session_id)
        report = await self._store.get_report(session_id, "latest")
        history = await self._store.list_messages(session_id)
        category_data = await self._store.get_category_data(session_id)

        usage_before = self._llm.usage.as_dict()
        escalations = [
            item_id
            for item_id, entry in cast(
                dict[str, dict[str, Json]], agent_state.get("report_items", {})
            ).items()
            if entry.get("status") == "open"
            and int(cast(int, entry.get("fails", 0))) >= self._escalate_after
        ]
        started = time.monotonic()
        ctx = TurnContext(
            llm=self._llm,
            adapter=self._adapter,
            emit=emit,
            card=draft.card,
            audit=audit,
            report_summary=json.dumps(report, indent=1)[:4000],
            data_summary=json.dumps(category_data, indent=1)[:2000],
            history="\n".join(
                f"{m['body'].get('role', '?')}: {m['body'].get('text', '')}"
                for m in history[-self._history_limit :]
            ),
            escalations=escalations,
            draft_retries=self._draft_retries,
        )
        graph = build_turn_graph(ctx)
        initial = cast(TurnState, {"turn_kind": turn_kind, "request": request})
        try:
            final = cast(TurnState, await graph.ainvoke(initial))
        except LlmUnavailable as exc:
            # degraded mode (PLAN.md 4.5): the turn fails visibly, REST reads live on
            logger.warning(
                "turn failed: llm unavailable",
                extra={"session_id": session_id, "turn_kind": turn_kind},
            )
            await emit({"type": "error", "code": "llm_unavailable", "detail": str(exc)})
            return "error"

        outcome = final.get("outcome", "failed")
        reply = final.get("reply", "")

        if outcome == "applied":
            ops = final["ops"]
            new_draft, patch = apply_change(
                draft,
                ops,
                seq=(await self._store.get_meta(session_id)).patch_count + 1,
                rationale=final.get("ops_summary", "change"),
                source_message_id=source_message_id,
                now=_now(),
            )
            await self._store.record_patch(
                session_id, new_draft, patch, expected_revision=draft.revision
            )
            await emit(
                {
                    "type": "patch_applied",
                    "seq": patch.seq,
                    "ops": patch.ops,
                    "summary": patch.rationale,
                }
            )
        elif outcome == "proposed":
            proposal_id = uuid.uuid4().hex[:12]
            options = final.get("options", [])
            agent_state["pending_proposal"] = {
                "id": proposal_id,
                "question": final.get("question", ""),
                "options": options,
            }
            await emit(
                {
                    "type": "proposal",
                    "proposal_id": proposal_id,
                    "question": final.get("question", ""),
                    "options": [{"id": o.get("id"), "label": o.get("label")} for o in options],
                }
            )

        await emit({"type": "assistant_message", "text": reply})
        await self._store.append_message(
            session_id, {"role": "assistant", "text": reply, "outcome": outcome}, now=_now()
        )

        usage_after = self._llm.usage.as_dict()
        metrics = cast(dict[str, int], agent_state.setdefault("metrics", {}))
        for key, after in usage_after.items():
            metrics[key] = metrics.get(key, 0) + after - usage_before.get(key, 0)
        await self._store.put_agent_state(session_id, agent_state)
        logger.info(
            "turn done",
            extra={
                "session_id": session_id,
                "turn_kind": turn_kind,
                "outcome": outcome,
                "llm_calls": usage_after["calls"] - usage_before["calls"],
                "duration_ms": int((time.monotonic() - started) * 1000),
            },
        )
        return outcome

    # ------------------------------------------------- convergence (PLAN 5.2)

    async def _track_report(
        self, session_id: str, agent_state: dict[str, Json], emit: Emit
    ) -> None:
        """On a new report: update per-item fail counts, resolve vanished items."""
        meta = await self._store.get_meta(session_id)
        last_seen = int(cast(int, agent_state.get("last_report_n", 0)))
        if meta.report_count == last_seen:
            return
        report = await self._store.get_report(session_id, "latest")
        current_ids = {str(i["id"]) for i in extract_report_items(report)}
        tracked = cast(dict[str, dict[str, Json]], agent_state.setdefault("report_items", {}))
        for item_id in current_ids:
            entry = tracked.setdefault(item_id, {"fails": 0, "status": "open"})
            entry["fails"] = int(cast(int, entry.get("fails", 0))) + 1
            entry["status"] = "open"
        for item_id, entry in tracked.items():
            if item_id not in current_ids and entry.get("status") == "open":
                entry["status"] = "resolved"
        agent_state["last_report_n"] = meta.report_count
        if last_seen:  # don't announce the session's very first report
            await emit({"type": "report_updated", "report": meta.report_count})

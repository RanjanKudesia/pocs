# Handoff — what's done, what's left

For the next session, which has the real `MODEL_CARD.json` / `CATEGORY_DATA.json`
and will wire up the remaining tools. Read [PLAN.md](PLAN.md) first for the
design; this file is the work ledger.

## What is done and verified

All five build phases (PLAN §8) against placeholder fixtures. 126 tests,
`mypy --strict` clean (38 files), ruff clean. Live uvicorn + WS smoke-tested.

- **Patch engine** — RFC 6902 dry-run / apply / undo / revert / diff /
  checkpoint; append-only audit; inverses computed per patch.
- **Stores** — memory + DynamoDB behind one contract, shared test suite;
  optimistic locking (conditional transact writes on draft revision);
  idempotency keys on checkpoints/reports; chat history; agent state.
- **REST** — sessions, card/version/diff/patch/message/data reads, checkpoint
  + report writes, size gates, health/readiness. No patch-write endpoint by
  design: only the agent mutates the card.
- **WS chat** — typed envelopes with per-connection seq, streaming markdown,
  turn serialization, reconnect snapshot with pending MCQ, broadcasts.
- **Agent** — LangGraph turn graph (intake → draft → check → apply/propose),
  bounded self-correction, impact scan, oscillation guard, MCQ proposals that
  survive restarts, convergence tracking with escalation, injection fencing,
  conversational markdown persona.
- **Review fixes (2026-08-31)** — patches now record `source_message_id`
  linking them to the chat message that caused them; a pending MCQ is restored
  if its answer-turn dies on LLM failure; intake/draft prompts get chat
  history (follow-ups like "make it 20 instead" now have context); respond
  gets a `<data>` fence (read-only grounding); invalid WS frames no longer
  kill the connection; `GET /report?n=abc` is 422 not 500.

## What the next session must do (needs the real model card)

Ranked; the first three are the point of the handoff.

1. **`RealCardAdapter`** ([refinement/adapter.py](refinement/adapter.py)) —
   implement `validate` / `dependencies` / `summarize` for the real structure.
   `dependencies` is the big win: parse formulas into a dependency graph so
   the impact scan (PLAN §5.1 layer 2) returns the exact affected set instead
   of string matches. Nothing else changes — the seam is the contract.
2. **Swap fixtures** — replace `fixtures/*.sample.json` with real (sanitized)
   card/data; re-run the suite; fix what real shapes break (likely: card >
   context window in the draft prompt, see gap G1).
3. **Wire the remaining toolbelt** (PLAN §6) into the graph — today the graph
   is a fixed pipeline; these exist in the engine/adapter but the LLM cannot
   invoke them:
   - `undo` / `revert_to` — engine functions exist ([engine/core.py](refinement/engine/core.py));
     a user saying "undo that" currently makes the LLM hand-write inverse ops
     instead of using the recorded inverses. Wire as a real tool or an intake
     intent.
   - `search_card` / `read_data` — exist in [adapter.py](refinement/adapter.py)
     but the agent only ever sees truncated summaries (4000/2000 chars). For
     real-sized documents the agent needs lookup tools, not bigger prompts.
   - `diff` / `mark_item` — expose to the agent for "what changed since v2?"
     and explicit report-item bookkeeping.
4. **Eval suite** — scripted refinement scenarios against the real card and a
   real model (PLAN §8 phase 5). The FakeLlm tests prove plumbing only.
5. **Live prompt tuning** — the persona/prompts were written blind; tune tone
   and JSON reliability against the actual LiteLLM-served model.
6. **Confirm LiteLLM shape** — client assumes an OpenAI-compatible proxy
   (`{base}/chat/completions`, Bearer key). If it's raw provider keys via the
   LiteLLM SDK instead, only [llm/client.py](refinement/llm/client.py) changes.

## Known gaps and accepted limitations (fine for POC, listed honestly)

- **G1 — full card in the draft prompt** ([agent/graph.py](refinement/agent/graph.py)):
  `json.dumps(card)` per attempt. Blows up on large real cards → needs
  section-scoped drafting via `search_card` (item 3 above).
- **G2 — metrics attribution**: `llm.usage` is one counter on a shared client;
  concurrent turns in *different* sessions can misattribute per-session token
  deltas. Per-session totals are approximate. Fix: per-turn usage return.
- **G3 — streaming usage not counted**: SSE responses record 0 tokens.
- **G4 — Dynamo housekeeping**: `list_sessions` is a table scan; IDEMP items
  have no TTL; the draft window lives inside the DRAFT item (400 KB cap if a
  window accumulates hundreds of patches between checkpoints).
- **G5 — unbounded in-process maps**: SessionLocks and ConnectionRegistry
  never evict. Harmless single-instance; add eviction before long uptimes.
- **G6 — no idempotency on `POST /sessions`**: an FE retry creates a second
  session. Add an `Idempotency-Key` there like checkpoints/reports.
- **G7 — data-change guard is prompt-level only**: intake is told to classify
  data-edit requests as discussion. A misclassification would still only patch
  the *card* (the draft prompt has no data), so data cannot be corrupted — but
  a deterministic guard belongs in phase 2.
- **G8 — no auth** on REST/WS (documented POC assumption); no CI config in the
  repo yet.

## Phase 2: category-data refinement — **NOT NOW**

> **Status: deliberately not built.** Groundwork only. Nothing honors the flag
> yet; data stays read-only until phase 2 is implemented. Do not enable.

Decided design (PLAN §9): data changes reuse the *same* machinery as the card
— patch-only writes, draft + checkpoint versions, audit, MCQ gates — pointed
at a second document. Groundwork already in place:

| Piece | Where | State |
|---|---|---|
| Feature flag `enable_data_refinement` | [config.py](refinement/config.py), `.env.example` | exists, default `false`, honored by nothing |
| Data write primitive `put_category_data` | store contract + both backends, tested | exists, no caller |
| Read endpoint `GET /sessions/{id}/data` | [api/app.py](refinement/api/app.py) | live (read-only is phase-1 behavior anyway) |
| Engine | [refinement/engine/](refinement/engine/) | already document-agnostic — zero changes needed |
| Adapter seam | [adapter.py](refinement/adapter.py) | generic; add a `DataAdapter` impl in phase 2 |

Phase-2 implementation checklist (in order):

1. Generalize draft/version/patch storage to be keyed by document
   (`card` | `data`) — new SKs (`DATA_DRAFT`, `DATA_VERSION#`, `DATA_PATCH#`),
   same conditional-write pattern; extend the shared store suite.
2. Checkpoint endpoint freezes **both** documents per validation run (the FE's
   validate click already implies both).
3. Intake gains a `data_change` intent; draft/check/apply nodes take the
   target document from state; oscillation + impact scan run per document.
4. Deterministic guard: when `enable_data_refinement` is false, a
   `data_change` intent is answered with the phase-2 explanation — never
   drafted (replaces the prompt-level guard, closes G7).
5. REST: `GET /sessions/{id}/data?version=n|draft`, data diffs, data patches
   in the audit listing (add a `document` field to `PatchEntry`).
6. WS: `patch_applied` gains `"document": "card" | "data"`.

## Quick verify

```bash
uv sync --extra dev && uv run pytest        # 126 passed
uv run mypy && uv run ruff check .          # clean
uv run uvicorn refinement.api.main:app      # then hit /docs
```

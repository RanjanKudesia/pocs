# Refinement Service — Plan

> **Status: built.** All five phases of §8 are implemented and green against
> the placeholder fixtures; see README for the run/verify record. The document
> stays the design reference; §8's development boundary (real card arrives →
> fixtures swap, `RealCardAdapter`, prompt tuning, evals) is the open work.

## 1. What we are building

A backend-only agentic service for **refining a category's model card through
conversation**. The UI is built by a separate team; this repository is the REST +
WebSocket contract it consumes.

The pipeline context: an upstream process produces two artifacts per product
category —

- **`MODEL_CARD.json`** — the business logic and formulas for the category.
- **`CATEGORY_DATA.json`** — the category's data.

A validation service (attached to the FE) runs tests against these and produces a
**report**: feedback, problems, failed tests, and why. This service takes that
report plus the two artifacts and lets a human refine the model card in a chat
session — the way you'd work with Claude: *"I don't think this rule is right,
change it"*, *"why is this formula failing?"*, *"make X behave like Y"*.

For each user message the agent either:

- **applies a change directly** when the ask is unambiguous, or
- **comes back with structured options / MCQs** when the ask is ambiguous or
  would break other logic in the card, and waits for the answer.

All edits are JSON patches against the model card. When the user clicks
**run validation** in the FE, the current draft is frozen as a new version
(v2, v3, …) and validation runs against that checkpoint; the resulting new
report flows back into the same session.

### Scope of phase 1 (this plan)

- **Model-card refinement only.** `CATEGORY_DATA.json` is read-only context —
  the agent may look things up in it, never mutate it.
- **Structure-agnostic.** The real structures of `MODEL_CARD.json` and
  `CATEGORY_DATA.json` are not known yet. Everything is built against opaque
  JSON with a single, well-defined seam where structure-specific logic will
  plug in later (see §4.3). Development runs against invented placeholder
  fixtures until the real files arrive.

### Out of scope (for now)

- Mutating `CATEGORY_DATA.json` (product phase 2 — reuses the same patch
  engine, see §9).
- Auth on the REST/WS surface (POC assumption: FE and BE on a trusted network).
- Multi-instance deployment.

## 2. Decisions made so far

| Decision | Choice |
|---|---|
| Apply policy | **Agent judgment.** Direct, unambiguous asks → patch applied immediately with a preview and one-step undo. Ambiguous or logic-breaking asks → options/MCQ, agent waits. |
| Persistence | **DynamoDB** (our own). DynamoDB Local for dev, `moto` for tests. |
| Report lifecycle | Report attached at session creation **and** updatable mid-session (after each validation run). Agent picks up the delta and re-plans. |
| Versioning | **Checkpoint-on-validation.** Patches accumulate on a working draft; the FE's "run validation" click calls our checkpoint endpoint, which freezes the draft as vN. Versions are immutable; undo works at patch level within the draft. |
| LLM access | **LiteLLM** — assumed to be a proxy endpoint (base URL + API key + model name via env). *To confirm.* |
| APIs | **FastAPI** (confirmed) — REST and WebSocket served from the same app. |

## 3. Stack

| Concern | Choice |
|---|---|
| Language / runtime | Python 3.12, `uv` with committed lockfile, `pytest` |
| HTTP + WebSocket | FastAPI + uvicorn |
| Agent orchestration | LangGraph — one graph invocation per user turn; interrupts for approvals/MCQs |
| LLM gateway | LiteLLM (`LITELLM_BASE_URL`, `LITELLM_API_KEY`, `MODEL` env vars) — provider/model swappable without code changes |
| Persistence | DynamoDB, single-table design |
| Patching | RFC 6902 JSON Patch (`jsonpatch`) + RFC 6901 JSON Pointer addressing |
| Quality bar | `ruff format` / `ruff check`, `mypy --strict`, pytest with fake-LLM harness |

## 4. Core design rules

### 4.1 Patches are the only write path

Nothing — not even the agent — mutates the model card directly. Every change is
an RFC 6902 JSON Patch:

- **draftable** — the agent composes ops without touching state;
- **dry-runnable** — ops apply to a copy first, returning a diff or a precise
  error;
- **diffable** — any two states compare cleanly;
- **undoable** — each applied patch stores its inverse;
- **auditable** — every patch records rationale, timestamp, and the chat
  message that caused it.

This is also what makes the service structure-agnostic: JSON Pointer paths work
on any JSON, so the entire write path is built before we ever see the real
model card.

### 4.2 Checkpoint versioning

```
session created            chat…                    FE: "run validation"
      │                      │                              │
      ▼                      ▼                              ▼
  v1 (frozen)  ──►  draft + patch, patch, undo, patch  ──►  v2 (frozen) ──► draft …
                                                            │
                                                            └─► validation runs on v2
                                                                → new report → back into session
```

- `v1` = the card as received at session creation.
- Chat patches accumulate on a **working draft**.
- `POST /sessions/{id}/checkpoints` freezes the draft as `vN` and returns the
  card for the validation service.
- The next report update references the version it validated against.
- Undo/revert operates within the current draft window; frozen versions are
  immutable.

### 4.3 The adapter seam (how unknown structure is handled)

All structure-specific knowledge lives behind one interface:

```python
class CardAdapter(Protocol):
    def validate(self, card: Json) -> list[Issue]: ...  # structural/domain checks
    def dependencies(self, card: Json, pointer: str) -> list[str]: ...  # what references this?
    def summarize(self, card: Json) -> str: ...  # card overview for agent context
```

Phase 1 ships **`OpaqueJsonAdapter`**: structural JSON checks and a generic
reference scan (string/pointer occurrences elsewhere in the card). When the real
`MODEL_CARD.json` arrives we implement **`RealCardAdapter`** — formula
dependency graphs, domain validation, a proper summary — and *nothing else in
the service changes*. The same seam later absorbs `CATEGORY_DATA.json`
refinement.

Placeholder fixtures (`fixtures/MODEL_CARD.sample.json`,
`fixtures/CATEGORY_DATA.sample.json`) are invented for development and tests,
clearly marked replaceable.

### 4.4 Concurrency model

One rule: **the draft is only ever mutated by one actor at a time, and every
mutation is conditional.**

- **One turn at a time per session.** Per-session serialization: WS messages,
  proposal answers and report updates are processed strictly in order. A
  message arriving mid-turn queues; the FE sees `state: busy`.
- **Optimistic locking.** The draft carries a monotonically increasing
  `revision`. Every write (patch, undo, checkpoint) is a DynamoDB conditional
  write on the expected revision; a stale write fails loudly (`409`) instead
  of clobbering. This holds even if the single-instance assumption is ever
  violated — correctness never depends on in-process locks alone.
- **Checkpoint semantics.** A checkpoint waits up to a configured timeout for
  the in-flight turn to finish, else returns `409 turn_in_progress`. A
  checkpoint with a **pending MCQ** is allowed — the draft is stable while the
  graph is interrupted; the MCQ survives and continues against the new
  version window.
- **Report update mid-turn / during a pending MCQ**: accepted and stored
  immediately, injected into agent context at the next turn boundary.
- **Undo is an audit event, not an erasure.** Undo/revert are recorded as
  patches themselves (kind `undo` / `revert`, ops = the inverse), so the
  audit trail is append-only and the draft is always *base version + window
  patches, in order*.

### 4.5 Failure handling & idempotency

- **Idempotency keys** (`Idempotency-Key` header) on `POST …/checkpoints` and
  `POST …/report`. A retried or double-clicked request returns the original
  result — never a duplicate version or report.
- **LLM failure policy**: hard timeout per call, bounded retries with jitter
  (max 2), then the turn fails visibly over WS. Never retry-forever, never
  silently.
- **Degraded mode**: if LiteLLM / the provider is down, chat is unavailable
  but every REST read (card, versions, diffs, patches) keeps working. The FE
  never loses access to the card because the LLM hiccuped.
- **Bounded self-correction**: when the LLM emits an invalid patch (bad
  pointer, wrong type), the dry-run error is fed back for at most 2 retries;
  after that the agent tells the user it could not produce a valid patch,
  with the errors.

## 5. Agent design (LangGraph)

```
user message
     │
     ▼
  intake ──────── classify: question / direct change / ambiguous feedback
     │
     ▼
  analyzer ────── impact scan vs rest of card; cross-check vs open report items
     │
     ▼
  router ──┬── direct ────► patcher → dry-run → apply → respond (preview + undo token)
           ├── ambiguous ─► proposer → ⏸ interrupt: MCQ over WS → answer → patcher → …
           │   /breaking
           └── discussion ► responder (no patch)
```

- **Apply policy** as decided: unambiguous → apply immediately with preview +
  one-step undo; ambiguous, or flagged by the impact scan as breaking other
  card logic → `proposal` (MCQ) that the FE renders; the graph **interrupts**
  and stays paused until the answer arrives.
- Interrupt state is persisted in DynamoDB, so a pending MCQ survives WS
  reconnects and service restarts.
- The current report is part of agent context. The agent tracks report items
  and marks them addressed as the conversation resolves them.
- Multiple sessions run concurrently, one per category; graph state is
  rehydrated per turn from the session store.
- **Prompt injection**: the report and the card are external input. They are
  fenced as *data* in prompts (never concatenated as instructions), and the
  apply-policy gates — dry-run, MCQ, preview + undo — bound what any injected
  text could cause even if the fencing fails.

### 5.1 Breakage detection — how a change is checked against the rest of the card

Four layers, cheapest and most deterministic first. Layers 1–2 find
*candidates* for breakage, layer 3 *judges* them, layer 4 is *ground truth*.

**Layer 1 — Structural (dry-run, deterministic).** `dry_run_patch` applies the
ops to a copy before anything is real. Catches mechanical breakage: dangling
JSON Pointers, type mismatches (a formula replaced by a number, an object where
an array was), ops that depend on keys an earlier op in the same patch removed.
Never wrong, but shallow.

**Layer 2 — Relation scan (`impact_scan`, deterministic).** When a patch
touches pointer `P`, scan the rest of the card for everything that *refers* to
it:

- *Phase 1 (`OpaqueJsonAdapter`)*: heuristic reference matching — the key
  name, its value, and its path searched as strings across the card. Rename
  `discount_rate` and it finds every formula string containing
  `discount_rate`. Crude, but requires zero knowledge of the card's structure.
- *Later (`RealCardAdapter`)*: a real **dependency graph** — parse the
  formulas, know which rules read which fields, walk the graph transitively. A
  change at node X returns the exact affected set, not string-match guesses.
  This upgrade is the single biggest payoff of the adapter seam.

**Layer 3 — Semantic judgment (the analyzer node, LLM).** Deterministic scans
cannot see that "set minimum order to 50" quietly contradicts a rule saying
"bulk pricing starts at 40 units." The analyzer takes the impact-scan hits,
pulls *those specific sections* of the card into context (plus the open report
items), and reasons about semantic conflict. Its verdict drives the router:

- clean → apply, with preview + undo token;
- conflicted → MCQ with the conflict spelled out: *"This breaks rule Y, which
  assumes X. Options: (a) also update Y like so, (b) keep Y and scope your
  change, (c) cancel."*

**Layer 4 — The validation service (authoritative).** Everything above is
pre-flight. The FE's validation run against the checkpoint is the real check;
whatever layers 1–3 missed comes back as a report delta *into the same
session*. On `report_updated`, the agent's first job is to correlate new
failures with the patches applied since the previous checkpoint — "failure Z
appeared after we changed W in v2, likely related" — using the patch audit
trail (§4.1).

Per user answer, the full path is:

```
draft patch → dry-run → impact scan → analyzer verdict → apply | MCQ
                                                    …later: checkpoint → validation confirms
```

Honest caveat: until the real card structure arrives, layer 2 is string-level
heuristics and layer 3 carries most of the weight. The loop stays safe anyway,
because layer 4 catches misses at the next checkpoint and feeds them back.

### 5.2 Convergence guard — what "fix it no matter what" honestly means

What the system guarantees by construction, versus what no LLM-based system
can promise:

| Guaranteed (by construction) | Not guaranteeable |
|---|---|
| Card never becomes structurally invalid (dry-run gate) | Agent always finds the *right* fix |
| Every change reversible and audited | Validation passes within N rounds |
| Nothing applied silently against user intent (MCQ + preview + undo) | No oscillation ever occurs naturally |
| Misses always surface at the next checkpoint (validator loop) | Fully autonomous fixing |

The contract: **agent + human converge on the fix; the system makes
convergence safe and pushed forward, not automatic.** Two mechanisms keep it
from looping forever:

- **Cross-checkpoint item tracking.** Report items are tracked across
  versions. If the same item is still failing after `N` validated versions
  (default 3), the agent stops proposing variations and escalates: it
  summarises what was tried, why it believes each attempt failed, and asks
  the user how to proceed.
- **Oscillation detection.** Before applying, the patcher checks whether the
  new ops' territory (pointer prefixes) intersects an earlier patch that a
  later patch already reverted in this session. If so, it flags the loop to
  the user ("we are about to redo what v2 undid") instead of applying.

## 6. The toolbelt

The agent's tools — patch/JSON tooling first, since that is the heart of the
service:

| Tool | Purpose |
|---|---|
| `get_card(pointer?)` | Read the whole card or a section by JSON Pointer |
| `search_card(query)` | Find where something lives (text / path search) — the agent should not need the full card in context every turn |
| `dry_run_patch(ops)` | Apply RFC 6902 ops to a copy → resulting diff, or precise per-op errors; never mutates |
| `apply_patch(ops, rationale)` | Apply to the draft; records patch + rationale + source chat message; returns an undo token |
| `undo(token?)` / `revert_to(patch_seq)` | Roll the draft back within the current version window |
| `diff(a, b)` | Diff two versions, or a version against the draft |
| `impact_scan(pointer)` | What else in the card references this? (generic scan via `OpaqueJsonAdapter` now; structure-aware later) |
| `list_report_items()` | The open feedback/failure items from the current report |
| `mark_item(id, status)` | Track a report item to resolution (addressed / rejected / deferred) |
| `ask_options(question, options[])` | Emit an MCQ proposal over WS and interrupt until answered |
| `read_data(pointer / query)` | **Read-only** lookup into `CATEGORY_DATA.json`, for grounding |

## 7. API surface

### 7.1 REST

| Endpoint | Purpose |
|---|---|
| `POST /sessions` | Create session: `{category, model_card, category_data, report}` → `session_id`; v1 frozen on creation |
| `GET /sessions` / `GET /sessions/{id}` | List / inspect sessions |
| `POST /sessions/{id}/report` | Updated report mid-session (post-validation); agent picks up the delta |
| `POST /sessions/{id}/checkpoints` | Freeze the draft as vN; returns the card for the validation run |
| `GET /sessions/{id}/card?version=n\|draft` | Fetch any version or the current draft |
| `GET /sessions/{id}/versions` | List checkpoints |
| `GET /sessions/{id}/diff?from&to` | Diff versions / draft |
| `GET /sessions/{id}/patches` | The audit trail |
| `GET /healthz` | Liveness/readiness |

### 7.2 WebSocket — `/sessions/{id}/ws`

Typed message envelopes with sequence numbers (resume-safe on reconnect):

| Message | Direction | Purpose |
|---|---|---|
| `user_message` | FE → BE | A chat turn |
| `assistant_message` | BE → FE | Streamed agent reply |
| `proposal` | BE → FE | MCQ: `{id, question, options[]}` |
| `proposal_answer` | FE → BE | The chosen option (or free-text override) |
| `patch_applied` | BE → FE | `{patch, diff, undo_token}` — preview of what changed |
| `checkpoint_created` | BE → FE | vN frozen |
| `report_updated` | BE → FE | New report ingested, delta summary |
| `state` | BE → FE | Session state snapshot on (re)connect |
| `error` | BE → FE | Typed errors |

### 7.3 DynamoDB

Single table:

```
PK = SESSION#{id}
SK ∈  META            — session record, current draft pointer, agent/interrupt state
      MSG#{seq}       — chat history
      VERSION#{n}     — frozen checkpoints
      PATCH#{seq}     — applied patches (+ inverse, rationale, source msg)
      REPORT#{n}      — report versions
      PROPOSAL#{id}   — MCQs and their answers
```

> ⚠️ **Open flag:** DynamoDB's 400 KB item cap. If real model cards / category
> data exceed it, blobs move to S3 with pointers in Dynamo. Deferred until we
> see real sizes.

### 7.4 Capacity & scale

- Sessions are I/O-bound; a single instance comfortably runs **hundreds of
  concurrent sessions**. The real ceiling is **LLM throughput** — provider
  rate limits and latency — not CPU.
- **Rate limiting + backpressure**: global and per-session caps on concurrent
  LLM calls. Excess turns queue and the FE is told (`state: busy`). Bursts
  degrade gracefully, not catastrophically.
- **Design rule for multi-instance later**: no in-memory state that is not
  rebuildable from DynamoDB. In-process locks and queues are conveniences;
  *correctness* comes from conditional writes (§4.4). Going multi-instance is
  then sticky WS routing at the load balancer — a deployment change, not a
  rewrite.

## 8. Build order

Each phase lands green (format, lint, types, tests) before the next starts.

1. **Patch engine + versioning core.** Pure Python, no LLM, no network:
   apply / dry-run / diff / undo / checkpoint. The heaviest unit tests live
   here — it is the foundation everything else calls.
2. **Sessions + REST + DynamoDB.** Session lifecycle against placeholder
   fixtures; DynamoDB Local for dev, `moto` in tests. Includes the
   concurrency substrate from §4.4 — optimistic locking on the draft
   revision, per-session locks, checkpoint semantics — and idempotency keys
   on checkpoints and reports (§4.5).
3. **WS chat, plain LLM.** Streaming, protocol, reconnection/resume, and
   per-session turn serialization. Plus the LLM failure policy and degraded
   mode (§4.5) and backpressure (§7.4). No tools yet — just conversation over
   the report.
4. **LangGraph agent + toolbelt + interrupts.** The MCQ/approval loop, the
   apply policy, impact scanning, the convergence guard (§5.2), bounded
   patch self-correction, and prompt-injection fencing. Graph tested with a
   scripted fake LLM.
5. **Report lifecycle + hardening.** Mid-session report updates, item
   tracking, limits, docs, and observability: structured logs with
   session/turn ids, per-turn tracing (OTel or LangSmith), token + cost
   metrics per session — and an **eval suite** of scripted refinement
   scenarios once the real card arrives (fake-LLM tests prove plumbing; only
   evals prove agent quality).

### The development boundary

Everything above works end-to-end against placeholder fixtures. **This is where
phase-1 development stops.** When the real `MODEL_CARD.json` arrives:

- swap the fixtures,
- implement `RealCardAdapter` (validation, formula dependency graph, summary),
- tune prompts against real content.

Additive only — no redesign.

## 9. Later: data refinement (product phase 2)

> Groundwork (flag, store primitive, read endpoint) is in place; the
> implementation checklist and its NOT-NOW status live in HANDOFF.md.

When `CATEGORY_DATA.json` becomes mutable, it goes through the **same** patch
engine, checkpoint model, and adapter seam — a `DataAdapter` alongside
`CardAdapter`, and the write-path tools pointed at a second document. The
architecture above is deliberately document-agnostic for this reason.

## 10. Open questions / assumptions to confirm

1. **LiteLLM** — proxy endpoint (base URL + key), or raw provider key through
   the LiteLLM SDK? Assumed proxy.
2. **Auth** — assumed out of scope for the POC (trusted network between FE and
   BE). Confirm.
3. **Report format** — unknown, treated as opaque JSON with a light
   item-extraction step; will firm up when a sample report exists.
4. **Card/data sizes** — drives the Dynamo-vs-S3 blob decision (§7.3).
5. **Session lifetime** — is a session per category long-lived (days, many
   validation rounds) or bounded like the interview-agent's one-hour session?
   Affects retention/TTL choices in Dynamo.

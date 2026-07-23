# Interview Agent

A backend service that runs a **single one-hour session** with a human category manager to
confirm, correct and complete a machine-inferred understanding of one product category's
Excel workbook.

Upstream produces two artifacts this service treats as opaque:

- **JSON 1** — every table in the workbook, extracted as structured data.
- **JSON 2** — an inferred relationship graph over those tables.

Both are machine-inferred and imperfect. This service is the human check on them. It produces
three things:

| Output | For | Written |
|---|---|---|
| **Model card** | the downstream answering agent | on finish |
| **Graph patch** | whoever produced JSON 2 | on finish |
| **Session document** | this service, for resuming | continuously, and on demand |

The React frontend is built by another team; this repository is the REST + WebSocket contract
it consumes, plus a dev-only harness. The full brief is [PLAN.md](PLAN.md).

## Status

**Complete and green.** All ten phases of the brief, plus a follow-up round closing gaps found
in review.

```
ruff format --check .              117 files
ruff check .                       clean
mypy --strict interview_agent      67 source files, no ignores without a comment
pytest                             653 passed, 1 skipped, 2 deselected, ~100% coverage
```

There is **one known blocker for multi-instance deployment** and a handful of smaller open
points — see [Open points and gaps](#open-points-and-gaps). Nothing is hidden in a TODO.

---

## Quick start

```bash
uv python install 3.12
uv sync --extra dev
cp .env.example .env          # then set IA_LLM_MODEL

uv run uvicorn interview_agent.main:app --reload
```

- API docs — `http://localhost:8000/docs`
- Dev harness — open [interview_agent/dev/harness.html](interview_agent/dev/harness.html)
  against a running server: two panes, every frame, the raw message stream.
- Read the notes the fixture produces, without a server:

  ```bash
  uv run python -m interview_agent.dev.render_preview
  ```

### The quality gate

All four must pass. `uv run pre-commit install` wires the first three to your commits.

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy --strict interview_agent
uv run pytest -q --cov=interview_agent --cov-report=term-missing --cov-fail-under=80
```

---

## Layout

```
interview_agent/
  main.py          app factory, lifespan, /health, /ready
  settings.py      the only place the environment is read
  logging.py       structlog JSON output + correlation IDs
  errors.py        one exception hierarchy, one error envelope

  domain/          pure model — no I/O, no framework, no upstream schemas
  ports/           Protocols describing every I/O boundary
  adapters/        concrete implementations, injected at the edges
  core/            commit engine, mappers, renderer, lookups, validation/,
                   coverage policy, card builder, graph patch
  agent/           the turn graph, its nodes, and prompts/ as versioned files
  session/         held working copy, autosave, the active-session registry
  api/             REST, the turn channel, and the wiring that assembles them
  dev/             tooling for this repository; excluded from the built wheel

fixtures/          static stand-ins for the upstream artifacts
docs/adr/          one record per non-negotiable rule
tests/
  unit/            pure and fast
  integration/     wired through the app
  e2e/             one whole session, start to card
  live/            the only path to a real provider; deselected by default
  fakes/           a double for every port
  golden/          renderer snapshot
```

The layering is enforced, not merely intended —
[tests/unit/test_architecture.py](tests/unit/test_architecture.py) walks the AST and asserts
that `domain/` imports no framework, adapters or core; that `ports/` imports no adapters; that
nothing outside its adapter imports `litellm`; that nothing outside `settings.py` reads the
environment; and that every module has a docstring.

---

## The rules that shape it

Seven non-negotiables from the brief. Each has a record in [docs/adr/](docs/adr/) saying what
it costs and naming the test that holds it.

| | Rule |
|---|---|
| [1](docs/adr/0001-single-writer.md) | All state moves through one commit path |
| [2](docs/adr/0002-deterministic-rendering.md) | The notes are generated from state, never written by a model |
| [3](docs/adr/0003-llm-proposes-never-commits.md) | The model proposes; the commit engine decides |
| [4](docs/adr/0004-scoped-commits.md) | A change may only touch the lines it names |
| [5](docs/adr/0005-agenda-is-code.md) | Which question comes next is decided by code |
| [6](docs/adr/0006-append-only-log.md) | State is a fold of an append-only log |
| [7](docs/adr/0007-one-session-one-version.md) | One session, one version |

### Anchors

Anchors are the vocabulary the whole system speaks. Every note, edit, proposal, question and
log line names one.

| Form | Example | Addresses |
|---|---|---|
| `overall.<facet>` | `overall.purpose` | the workbook as a whole |
| `<table_id>.<facet>` | `weekly_sales.meaning` | one table |
| `rel.<rel_id>.<facet>` | `rel.sales_to_products.status` | one link between tables |

Segments are lowercase slugs; `rel` and `overall` are reserved. `Anchor.parse(str(a)) == a`
for every anchor.

### One writer, one log

Every mutation becomes a `Change` and passes through `CommitEngine`, which assigns a strictly
increasing sequence number, appends to the log, and applies it. A change declares the anchors
it may touch and is refused if it reaches further — checked **twice**, once against its own
deltas before applying and once by diffing the two states after. The second check is what holds
when the first is lied to.

State is the fold of the log. Undo appends an inverse entry; nothing is removed. Saved
documents store the *starting* state and the log rather than the current state, so a document
cannot disagree with its own history.

### The notes are generated

`core/renderer.py` is a pure function from state to a list of blocks — headings and addressable
note blocks, not an HTML string. A golden snapshot and a ten-run determinism test hold it to
byte-identical output; a further test asserts the rendered text contains none of `grain`,
`foreign key`, `cardinality`, `schema`, `join` or `primary key`. The manager reads business
English or nothing.

### The agenda is code

`core/coverage_policy.py` decides what to ask next. Priority is an explicit scoring function —
`BASE_SCORES[kind] + 10 × dependents` — so a table's meaning outranks any single link touching
it. Ties break on blocking, then priority, then anchor, then id: the same state always yields
the same question.

Seeding draws on the notes *and* the data. A link the workbook fully confirms produces no
question; one it contradicts becomes a `contradiction` question carrying the evidence:

```
[130 blocking] We read Weekly Sales as: "One row for every product sold in one shop in one
               week." Is that right, or is it not quite how you would put it?
[ 80 blocking] We think weekly sales and product list belong together, but the figures do not
               quite agree. 47 product_code values are used in 'Weekly Sales' but missing
               from 'Product List'… Is that expected?
[ 50 optional] We could not work out how promotions and weekly sales relate to each other.
```

---

## The turn

```
intake ─┬─ direct edit ────────────────► propose ─► reflect ─► advance ─► end
        ├─ answer / correction ─► interpret ─► propose ─► reflect ─► advance ─► end
        ├─ lookup request ──────► lookup ──────────────────────────► advance ─► end
        └─ navigation / other ─────────────────────────────────────► advance ─► end
```

**A normal turn costs exactly two model calls** — `interpret` and `reflect`. Intake settles the
common cases by looking: a direct edit arrives structurally tagged, an empty turn is nothing,
and a statement made while a question is on the table is an answer. The model is reached for
only when the text is genuinely ambiguous. A tagged edit costs **zero** calls.

`interpret` returns proposals with `seq is None`; committing happens through the commit engine.
An anchor that does not resolve becomes a request for clarification, never a guess. It may
*add* a line that does not exist yet — an exclusion, a rule — but only on a table or link the
workbook actually has. Adding a note is allowed; inventing a table is not.

`propose` commits a clean single-line change outright and **interrupts** for anything else:
failed validation, more than one line, or a blast radius over the thresholds. The interrupt is
a real checkpointed LangGraph one, so the manager's yes or no resumes the same turn. A
rejection consumes no sequence number.

### Validation reports; it never refuses

A check returns `passed`, `failed_with_evidence` or `requires_confirmation`, and the commit
engine decides. A manager may always override: the claim commits, and the evidence it
contradicted is recorded on the change beside the reason.

- **format** — does the value fit the kind of line it is going on?
- **data** — does the workbook support the claim? Each result carries counts *and* a sentence
  the manager can argue with: *"Three shop_code values appear on two rows each in 'Shops':
  SH-014, SH-032, SH-088."*
- **blast radius** — how much would this remove? Above the thresholds, or if it would empty a
  section, it needs an explicit yes.

### Six lookups, and no seventh

`core/lookup.py` is a fixed surface, not query execution: `list_missing_values`, `count_rows`,
`distinct_values`, `column_summary`, `sample_rows`, `find_duplicates`. The model picks an
operation and arguments; an unknown operation, an unexpected argument or a missing one is
refused before anything runs. Every result is capped by `IA_LOOKUP_MAX_RESULTS` and carries a
sentence ready to be said out loud.

### One model boundary

`adapters/llm_litellm.py` is the only file importing `litellm`. Temperature zero, JSON output,
validation against the caller's own model.

- **Transient failures** (timeouts, 429s, 5xx) retry with exponential backoff and jitter,
  waited through the injected clock so no test sleeps.
- **An unusable reply** gets exactly **one** repair with the validation errors appended, and is
  never retried further.

Prompts live in [interview_agent/agent/prompts/](interview_agent/agent/prompts/), each
declaring its name, version and variables. Rendering checks variables both ways; loading checks
that placeholders and declarations agree. `LLMResult.parsed` is already the caller's model, so
no raw model output reaches anything downstream.

---

## The contract

### REST

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/sessions` | What can be interviewed, and any session open on it |
| `POST` | `/sessions` | Start: loads both artifacts, seeds the agenda, returns the notes |
| `GET` | `/sessions/{id}` | Status, coverage, the question on the table |
| `GET` | `/sessions/{id}/document` | The rendered notes, with the sequence they reflect |
| `GET` | `/sessions/{id}/changes` | The change log |
| `GET` | `/sessions/{id}/transcript` | The conversation, joined to the changes it produced |
| `POST` | `/sessions/{id}/resume` | Put a saved session back on the air |
| `POST` | `/sessions/{id}/save` | Write the working copy now |
| `POST` | `/sessions/{id}/finish` | Mark complete; card and patch build in the background |
| `GET` | `/sessions/{id}/card` | Where the card build got to |
| `POST` | `/sessions/{id}/card/rebuild` | Write the card out again, same version |
| `GET` | `/health` | Liveness — cannot fail |
| `GET` | `/ready` | Readiness — storage, both artifacts, card template |

### WebSocket — `/ws/sessions/{id}`

One socket per session; a second is closed with `connection_already_open`.

**Client → server:** `message`, `edit`, `confirm`, `undo`, `defer`, `ping`
**Server → client:** `document`, `transcript`, `ack`, `block_update`, `chat`, `proposal`,
`coverage`, `saved`, `heartbeat`, `pong`, `error`

**The ack goes out before any model work begins** — that is what lets a line start settling on
screen the instant the manager stops typing, and there is a test that holds it. Everything
carrying state change carries `seq`, so a client can spot a gap. Connecting sends the document
and the transcript first, so a reconnect catches up with no special path.

Identity is out of scope: the actor arrives in an `X-Actor` header from an upstream trusted
source, and `api/deps.py:current_actor` is the single seam where a real check belongs.

---

## The conversation, and picking a session back up

Two records come out of a session, and they are joined:

- **The change log** — every decision, with actor, origin, sequence number and the evidence any
  override contradicted.
- **The transcript** — every *exchange*, including those that changed nothing: what the manager
  said, what the agent asked, what a lookup answered, what was set aside.

They join on `turn_id`, and an utterance that caused a commit carries its `seq`. A line of the
notes traces back to the sentence that settled it; a question never answered still shows what
was said around it.

Both persist with the working copy, so `POST /sessions/{id}/resume` puts an interrupted session
back exactly where it was — notes, agenda and conversation. Starting a *second* session for a
category is still an error: resuming is picking the same sitting back up, not starting another.

---

## The two artifacts a session produces

### The model card

`core/card_builder.py` fills the shape
[fixtures/model_card.template.json](fixtures/model_card.template.json) declares. Meanings
inline; **evidence as a pointer, not a payload**, so example values never travel in the card.
Uncertainty is carried through — anything that ended `unsure`, `open` or `set_aside` is marked
`settled: false`, and a question deliberately set aside appears in `open_items` with its
reason. One version per finished session, incrementing from the highest stored.

### The graph patch

`core/graph_patch.py` reads the same change log for a different reader — whoever produced JSON
2 — and says where their inference was wrong, in **their** vocabulary:

```json
{
  "anchor": "weekly_sales.meaning",
  "upstream_path": "tables[weekly_sales].inferred_meaning",
  "inferred": "One row for every product sold in one shop in one week.",
  "agreed":   "Each row is one product, in one shop, for one week.",
  "decided_by": "alex.manager",
  "overrode_evidence": null
}
```

Only the manager's own decisions appear — seeding is ours, not a correction. The last word on a
line wins. A line the manager *added* has no `upstream_path`, and saying so is more useful than
inventing one.

---

## Operating it

`GET /health` **deliberately cannot fail** — a liveness probe that depends on storage restarts
a healthy process every time a bucket has a bad minute. `GET /ready` is where dependency checks
belong and reports each separately.

The turn channel is bounded four ways, and every refusal leaves the socket usable:

| Bound | Setting | Behaviour |
|---|---|---|
| Size | `IA_WS_MAX_MESSAGE_BYTES` | Oversized frames refused |
| Rate | `IA_WS_RATE_LIMIT_PER_MINUTE` | Sliding window per session; the ack still goes first |
| Silence | `IA_WS_HEARTBEAT_INTERVAL_S` × `IA_WS_MISSED_HEARTBEATS` | Heartbeat, then close a dead socket so the slot frees |
| Time | `IA_WS_TURN_TIMEOUT_S` | A long turn is abandoned and reported; nothing is committed |

Shutdown waits `IA_SHUTDOWN_GRACE_S` for turns in flight, forces a save of every dirty working
copy, then closes. Nothing said in the last two minutes is lost to a deploy.

Logging is structlog JSON with a correlation id per session and per turn. Every commit logs at
INFO with session, sequence, anchors and origin; every model call logs model, latency, tokens,
cost and whether it validated first time. Note content and workbook values never appear above
DEBUG.

---

## Configuration

Every setting is read once into a single `Settings` object
([interview_agent/settings.py](interview_agent/settings.py)) and prefixed `IA_`. Nothing else in
the codebase reads the environment, and a misspelt `IA_` variable stops startup rather than
being silently ignored.

| Variable | Default | Meaning |
|---|---|---|
| `IA_ENVIRONMENT` | `dev` | `dev` \| `test` \| `prod`. Non-dev switches logging to JSON |
| `IA_LOG_LEVEL` | `INFO` | `DEBUG` … `CRITICAL` |
| `IA_STORAGE_ROOT` | `.data` | Filesystem root for the local storage adapter |
| `IA_JSON1_PATH` | `fixtures/json1_extraction.json` | Extraction artifact |
| `IA_JSON2_PATH` | `fixtures/json2_relationship_graph.json` | Relationship graph artifact |
| `IA_CARD_TEMPLATE_PATH` | `fixtures/model_card.template.json` | Card shape, checked by `/ready` |
| `IA_LLM_MODEL` | **required** | LiteLLM model identifier |
| `IA_LLM_TIMEOUT_S` | `60` | Per-call LLM timeout |
| `IA_LLM_BASE_URL` | unset | Override the provider endpoint |
| `IA_LLM_TEMPERATURE` | `0` | Zero everywhere |
| `IA_LLM_MAX_ATTEMPTS` | `3` | Attempts per call, transient failures only |
| `IA_LLM_BACKOFF_BASE_S` | `0.5` | First backoff; doubles with jitter |
| `IA_MAX_NOTE_TEXT_CHARS` | `600` | Longest a single line of the notes may be |
| `IA_VALIDATION_EXAMPLE_LIMIT` | `5` | Example values a piece of evidence may list |
| `IA_LOOKUP_MAX_RESULTS` | `25` | Most values or rows a lookup may return |
| `IA_LOOKUP_SAMPLE_SEED` | `20260723` | Seed for sampled rows, so answers repeat |
| `IA_BLAST_RADIUS_MAX_NOTES_REMOVED` | `3` | Above this, confirmation required |
| `IA_BLAST_RADIUS_MAX_PROPORTION` | `0.25` | Above this share removed, confirmation required |
| `IA_WS_MAX_MESSAGE_BYTES` | `32768` | Largest frame the socket will read |
| `IA_WS_RATE_LIMIT_PER_MINUTE` | `60` | Turns per session per minute |
| `IA_WS_HEARTBEAT_INTERVAL_S` | `30` | Quiet time before a heartbeat |
| `IA_WS_MISSED_HEARTBEATS` | `3` | Heartbeats ignored before closing as dead |
| `IA_WS_TURN_TIMEOUT_S` | `120` | Longest one turn may take |
| `IA_SHUTDOWN_GRACE_S` | `5` | How long shutdown waits for in-flight work |
| `IA_AUTOSAVE_INTERVAL_S` | `120` | Autosave cadence for a dirty working copy |

Provider credentials are read by LiteLLM from its own conventional variables (e.g.
`ANTHROPIC_API_KEY`). No secrets live in source or fixtures.

---

## Testing

```bash
uv run pytest                     # everything except the live tests
uv run pytest -m live_llm         # the only path to a real provider
```

**No test calls a real LLM or touches real AWS.** Every port has a fake in
[tests/fakes/](tests/fakes/); S3 runs under moto. The single escape hatch is
[tests/live/](tests/live/), deselected by default and skipped without credentials — it exists so
that "the adapter works against a real model" is something somebody has checked, rather than
something the fake has implied.

Tests worth knowing about:

| Test | Holds |
|---|---|
| `test_the_llm_cannot_write_outside_what_the_manager_named` | the brief calls this the most important test in the suite |
| `test_commit_refuses_a_change_that_reached_further_than_its_deltas` | monkeypatches `apply_change` into a cascading version; asserts refusal |
| `test_fold_equals_applied_state_over_random_change_sequences` | hypothesis, 75 generated change scripts |
| `test_storage_port_contract_*` | the same assertions against local, S3-under-moto and the fake |
| `test_render_contains_no_technical_vocabulary` | word-boundary check over every visible string |
| `test_full_turn_makes_exactly_two_llm_calls` | the turn budget |
| `test_ack_sent_before_llm_called` | responsiveness, with a deliberately slow fake |
| `test_full_session_happy_path` | create → answer → edit → look up → override → save → finish → card |

The one skipped test is deliberate: `classify_turn` produces a label, not prose, so the
banned-vocabulary check does not apply to it.

---

## Swapping the fixtures for real upstream artifacts

`JSON 1` and `JSON 2` are deliberately opaque: `RawGraph` and `RawData` are mappings, and
exactly one module reads inside each.

1. **Write an adapter.** Implement `GraphSourcePort` / `DataSourcePort` — `load()` and, for the
   graph, `categories()`. [adapters/graph_fixture.py](interview_agent/adapters/graph_fixture.py)
   is the shape to copy.
2. **Change one mapper each.** `core/graph_mapping.py` and `core/data_mapping.py` are the only
   modules that know the upstream shape. Their internal models are lenient, so fields upstream
   adds are ignored rather than fatal. `graph_mapping.upstream_path` maps back the other way for
   the patch.
3. **Wire it in `api/deps.py:build_runtime`.** Nothing else changes.

Two things to expect from real data:

- **Table ids become anchor segments**, so non-slug ids need normalising in the mapper.
- **Note text flows into the notes**, so if upstream writes `"grain: sku × store × week"` the
  banned-vocabulary test will fail — correctly. The fix is a translation step in the mapper, not
  a looser test.

### The fixtures

Static and hand-maintained, per the brief. `json1_extraction.json` carries four deliberate
defects the validators are tested against: a genuinely unique column
(`product_list.product_code`), a column that looks unique but repeats three times
(`shops.shop_code`), **exactly 47** product codes used in sales but absent from the product
list, and 23 blank `net_sales`. Change them and several tests will tell you.

---

## Open points and gaps

Nothing below is hidden in a TODO. Ordered by how much it matters.

### Blocks multi-instance deployment

**The session registry is in-memory.** `SessionRegistry` holds sessions in a dict, so the
one-per-category rule only holds on a single node. Two instances behind a load balancer would
each let a manager open the same category, and both would mint a card version. Needs a shared
lock — Redis, or a conditional write against storage — plus a decision about where that lives.
Recorded in [ADR 7](docs/adr/0007-one-session-one-version.md). **Safe on one instance; do not
scale out without fixing this.**

### Known limitations, accepted

- **Undo of a *removal* restores the line at the end of the note list**, not where it sat —
  nothing records its position. The renderer groups by sheet and table, so the document the
  manager reads is unaffected. Documented in `apply_change` and
  [ADR 6](docs/adr/0006-append-only-log.md).
- **The card build dies with the process.** Graceful shutdown awaits it; `SIGKILL` does not.
  `POST /card/rebuild` is the recovery, but somebody has to trigger it.
- **`Change.reason` truncates the manager's message to 200 characters.** The full text is in the
  transcript, so nothing is lost — but the log entry alone is a summary.
- **Turns are processed one at a time** per socket. Correct for one manager at one keyboard;
  worth knowing if that assumption ever changes.

### Not built, and would need a decision first

- **No authentication.** `X-Actor` is taken on trust from upstream. The seam is marked and is
  the only place a real check belongs.
- **No pagination anywhere.** `/changes` and `/transcript` return everything. Fine for an hour;
  not for a hundred sessions replayed.
- **No metrics or tracing.** Structured logs only — though there is a correlation id per session
  and per turn ready for whatever collector you use.
- **The graph patch is written, not delivered.** It lands in storage through
  `GraphPatchSinkPort`; nothing notifies the graph producer that it is there.
- **Prompt versions are declared but not pinned per session.** A prompt edited mid-session would
  apply immediately. `LLMResult.prompt_version` records what was used, so it is traceable after
  the fact.

### Someone else's, by the brief (§7)

The React frontend, the extraction step, the relationship-graph step, the answering agent, the
real model card schema, authentication and authorisation, multi-user editing, and any DynamoDB
implementation. Pointers in the card are opaque strings by design.

---

## Error envelope

Every deliberate failure descends from `InterviewAgentError` and serialises identically over
REST and WebSocket:

```json
{
  "type": "error",
  "code": "session_already_active",
  "message": "Beverages already has an open session.",
  "details": {},
  "client_ref": "ref-9"
}
```

`details` and `client_ref` appear only when they apply. Codes are stable; messages are for
humans.

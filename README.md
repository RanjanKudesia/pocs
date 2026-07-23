# Interview Agent

A backend service that runs a **single one-hour session** with a human category manager to
confirm, correct and complete a machine-inferred understanding of one product category's
Excel workbook. Its output is a **model card** — the agreed set of meanings — consumed
later by a downstream answering agent.

Upstream produces two artifacts this service treats as opaque:

- `JSON 1` — every table in the workbook, extracted as structured data
- `JSON 2` — an inferred relationship graph over those tables

Both are imperfect. This service is the human check on them.

The React frontend is built by another team; this repository provides the REST + WebSocket
contract it consumes, plus a dev-only HTML harness.

See [PLAN.md](PLAN.md) for the full brief and phase plan.

## Status

**All ten phases complete, plus a follow-up round** closing the gaps found in review:
the conversation is now kept and sessions can be resumed, a manager can set a question
aside, the agent can add lines nobody thought to ask about, and the corrections a session
makes are handed back to whoever produced the relationship graph.

## Requirements

- Python 3.12
- [uv](https://docs.astral.sh/uv/)

## Install

```bash
uv python install 3.12
uv sync --extra dev
cp .env.example .env      # then set IA_LLM_MODEL
```

## Run

```bash
uv run uvicorn interview_agent.main:app --reload
curl localhost:8000/health
```

Interactive API docs at `http://localhost:8000/docs`.

## See the notes

Renders the fixture category's understanding as plain English:

```bash
uv run python -m interview_agent.dev.render_preview
```

## Test

```bash
uv run pytest
```

Tests never call a real LLM and never touch real AWS. The one opt-in escape hatch is
[tests/live/](tests/live/), marked `@pytest.mark.live_llm` and deselected by default:

```bash
IA_LLM_MODEL=anthropic/claude-sonnet-5 uv run pytest -m live_llm
```

It skips itself without provider credentials. It exists so that "the adapter works against a
real model" is something somebody has checked, rather than something the fake has implied.

## Quality gate

All four must pass before a phase is considered done:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy --strict interview_agent
uv run pytest -q --cov=interview_agent --cov-report=term-missing --cov-fail-under=80
```

Install the git hooks that enforce the first three on commit:

```bash
uv run pre-commit install
```

## Operating it

| Path | Purpose |
|---|---|
| `GET /health` | Liveness. Deliberately cannot fail — a probe that depends on storage restarts a healthy process every time a bucket has a bad minute. |
| `GET /ready` | Readiness. Checks storage, both upstream artifacts, and that the card still matches the shape the template declares; 503 if any fails. |

The turn channel is bounded four ways, and every one of them leaves the socket usable:

- **Size** — frames over `IA_WS_MAX_MESSAGE_BYTES` are refused.
- **Rate** — `IA_WS_RATE_LIMIT_PER_MINUTE` turns in any sixty seconds. The ack still goes out
  first: a rate limit is no reason for the interface to feel unresponsive. Heartbeats cost no
  allowance.
- **Silence** — after `IA_WS_HEARTBEAT_INTERVAL_S` of quiet the server sends a heartbeat, and
  after `IA_WS_MISSED_HEARTBEATS` of them closes the socket. One connection per session means
  a half-open socket would otherwise hold the slot until the process restarted.
- **Time** — a turn that runs past `IA_WS_TURN_TIMEOUT_S` is abandoned and reported. Nothing
  is committed, the manager can try again, and a hung model does not take the session down.

Shutdown waits `IA_SHUTDOWN_GRACE_S` for turns in flight, forces a save of every dirty working
copy, then closes. Nothing a manager said in the last two minutes is lost to a deploy.

## Architecture decisions

Each non-negotiable rule has a record in [docs/adr/](docs/adr/) saying what it costs and which
test holds it:

| | |
|---|---|
| [1](docs/adr/0001-single-writer.md) | All state moves through one commit path |
| [2](docs/adr/0002-deterministic-rendering.md) | The notes are generated from state, never written by a model |
| [3](docs/adr/0003-llm-proposes-never-commits.md) | The model proposes; the commit engine decides |
| [4](docs/adr/0004-scoped-commits.md) | A change may only touch the lines it names |
| [5](docs/adr/0005-agenda-is-code.md) | Which question comes next is decided by code |
| [6](docs/adr/0006-append-only-log.md) | State is a fold of an append-only log |
| [7](docs/adr/0007-one-session-one-version.md) | One session, one version; sessions are never resumed |

## Swapping the fixtures for real upstream artifacts

`JSON 1` and `JSON 2` are deliberately opaque: `RawGraph` and `RawData` are mappings, and
exactly one module reads inside each.

1. **Write an adapter.** Implement `GraphSourcePort` / `DataSourcePort` — one method, `load`.
   `adapters/graph_fixture.py` is the shape to copy.
2. **Change one mapper each.** `core/graph_mapping.py` and `core/data_mapping.py` are the only
   modules that know the upstream shape. Their internal models are lenient, so fields upstream
   adds are ignored rather than fatal.
3. **Wire it in `api/deps.py:build_runtime`.** Nothing else changes.

Two things to expect from real data: table ids become anchor segments, so non-slug ids need
normalising in the mapper; and note text flows into the notes, so if upstream writes
`"grain: sku × store × week"` the banned-vocabulary test will fail — correctly. The fix is a
translation step in the mapper, not a looser test.

The model card template is a placeholder owned by the team that consumes the card. `CardSinkPort`
is the seam.

## Configuration

Every setting is read once into a single `Settings` object
([interview_agent/settings.py](interview_agent/settings.py)) and prefixed `IA_`. Nothing else
in the codebase reads the environment.

| Variable | Default | Meaning |
|---|---|---|
| `IA_ENVIRONMENT` | `dev` | `dev` \| `test` \| `prod`. Non-dev switches logging to JSON. |
| `IA_LOG_LEVEL` | `INFO` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` |
| `IA_STORAGE_ROOT` | `.data` | Filesystem root for the local storage adapter |
| `IA_JSON1_PATH` | `fixtures/json1_extraction.json` | Extraction artifact |
| `IA_JSON2_PATH` | `fixtures/json2_relationship_graph.json` | Relationship graph artifact |
| `IA_CARD_TEMPLATE_PATH` | `fixtures/model_card.template.json` | Model card shape placeholder |
| `IA_LLM_MODEL` | **required** | LiteLLM model identifier |
| `IA_LLM_TIMEOUT_S` | `60` | Per-call LLM timeout, seconds |
| `IA_MAX_NOTE_TEXT_CHARS` | `600` | Longest a single line of the notes may be |
| `IA_LOOKUP_MAX_RESULTS` | `25` | Most values or rows a single lookup may return |
| `IA_LOOKUP_SAMPLE_SEED` | `20260723` | Seed for sampled rows, so answers repeat |
| `IA_VALIDATION_EXAMPLE_LIMIT` | `5` | How many example values a piece of evidence may list |
| `IA_BLAST_RADIUS_MAX_NOTES_REMOVED` | `3` | Above this many removed lines, confirmation is required |
| `IA_BLAST_RADIUS_MAX_PROPORTION` | `0.25` | Above this share of the document removed, confirmation is required |
| `IA_AUTOSAVE_INTERVAL_S` | `120` | Autosave cadence for a dirty working copy, seconds |
| `IA_LLM_BASE_URL` | unset | Override the provider endpoint |
| `IA_LLM_TEMPERATURE` | `0` | Zero everywhere |
| `IA_LLM_MAX_ATTEMPTS` | `3` | Attempts per call, transient failures only |
| `IA_LLM_BACKOFF_BASE_S` | `0.5` | First backoff wait; doubles with jitter |
| `IA_WS_MAX_MESSAGE_BYTES` | `32768` | Largest frame the socket will read |
| `IA_WS_RATE_LIMIT_PER_MINUTE` | `60` | Turns one session may take per minute |
| `IA_WS_HEARTBEAT_INTERVAL_S` | `30` | Quiet time before the server sends a heartbeat |
| `IA_WS_MISSED_HEARTBEATS` | `3` | Heartbeats ignored before the socket is closed as dead |
| `IA_WS_TURN_TIMEOUT_S` | `120` | Longest one turn may take before it is abandoned |
| `IA_SHUTDOWN_GRACE_S` | `5` | How long shutdown waits for in-flight work |

Provider credentials are read by LiteLLM from its own conventional variables (e.g.
`ANTHROPIC_API_KEY`). No secrets live in source or fixtures.

## Layout

```
interview_agent/
  main.py        FastAPI app factory, lifespan, /health
  settings.py    the only place the environment is read
  logging.py     structlog JSON output + correlation-ID binding
  errors.py      one exception hierarchy, one error envelope
  domain/        pure model: anchors, notes, evidence, session state
  ports/         Protocols describing every I/O boundary
  adapters/      concrete implementations, injected at the edges
  core/          the commit engine, the mappers, the renderer, lookups, validation/
  session/       the held working copy, autosave, the active-session registry
  agent/         the turn graph, its nodes, and prompts/ as versioned files
  api/           REST, the turn channel, and the wiring that assembles them
  dev/           developer tooling, never imported by the service
fixtures/        static stand-ins for the upstream artifacts
tests/
  unit/          pure, fast
  integration/   wired through the app
  golden/        renderer snapshots
```

```
docs/adr/        one record per non-negotiable rule
```

## Anchors

Anchors are the vocabulary the whole system speaks — every note, edit, proposal and log line
names one. Three forms:

| Form | Example | Addresses |
|---|---|---|
| `overall.<facet>` | `overall.purpose` | the workbook as a whole |
| `<table_id>.<facet>` | `weekly_sales.meaning` | one table |
| `rel.<rel_id>.<facet>` | `rel.sales_to_products.status` | one link between tables |

Segments are lowercase slugs; `rel` and `overall` are reserved. `Anchor.parse(str(a)) == a`
for every anchor.

## One writer, one log

Every mutation — from chat, from a direct edit, from the agent — becomes a `Change` and
passes through `CommitEngine`. Nothing else writes to session state. The engine assigns a
strictly increasing sequence number, appends to the log, and applies the change.

A change declares the anchors it may touch, and is refused if it reaches further. That is
checked twice: before applying, comparing the declared scope against the deltas; and after,
comparing the two states directly. The second check is what stops a change from cascading
into neighbouring lines regardless of who wrote it — including the model.

The log is the truth and state is a fold of it. `ChangeLog.fold(initial_state)` replays from
scratch, and a hypothesis property test asserts it always equals the state built by applying
changes one at a time. Undo appends an inverse entry; nothing is ever removed, so the log
always explains the state.

Saved documents store the starting state and the log rather than the current state — loading
folds it back, so a document cannot disagree with its own history.

## The conversation, and picking a session back up

Two records come out of a session, and they are joined:

- **The change log** — every decision, with actor, origin, sequence number and the
  evidence any override contradicted.
- **The transcript** — every *exchange*, including the ones that changed nothing: what
  the manager said, what the agent asked, what a lookup answered, what was set aside.

They join on `turn_id`, and an utterance that caused a commit carries its `seq`. So a line
of the notes can be traced back to the sentence that settled it, and a question that was
never answered still shows what was said around it.

The transcript is kept beside the log rather than inside it, because an utterance is not a
state change — see [ADR 6](docs/adr/0006-append-only-log.md).

Both are persisted with the working copy, so `POST /sessions/{id}/resume` puts an
interrupted session back exactly where it was: notes, agenda and conversation. Starting a
*second* session for a category is still an error — resuming is picking the same sitting
back up, not starting another.

## Handing corrections back upstream

The card tells the answering agent what things mean. `core/graph_patch.py` reads the same
change log for a different reader — whoever produced the relationship graph — and says
where their inference was wrong, in **their** vocabulary:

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

Only the manager's own decisions appear — seeding is ours, not a correction of anything.
The last word on a line wins, so someone who corrects themselves three times produces one
entry. A line the manager *added* has no `upstream_path`, and saying so is more useful than
inventing one. Written on finish, alongside the card, through `GraphPatchSinkPort`.

## The card

`core/card_builder.py` fills the shape
[fixtures/model_card.template.json](fixtures/model_card.template.json) declares — an identity
block, the meanings inline, and references for anything bulky. The template's internals belong
to the team that consumes the card, so nothing here designs them.

Meanings are inline; **evidence is a pointer, not a payload**, so example values never travel
in the card. Every reference is `{ref_id, kind, pointer}` with an opaque pointer standing in
for a key in whatever store downstream uses.

Uncertainty is carried through rather than tidied away: a line that ended `unsure`, `open` or
`set_aside` appears marked `settled: false`, and a question deliberately set aside appears in
`open_items` with the reason it was.

One version per finished session, incrementing from the highest already stored. Finishing
twice does not mint a second version.

## Storage

Two adapters — the local filesystem and S3 — behind one `StoragePort`, held together by a
contract suite that runs the same assertions against the local adapter, the S3 adapter under
moto, and the in-memory fake. That test is what keeps the abstraction honest.

The S3 adapter assumes bucket versioning, runs boto3 off the event loop, and retries only what
is worth retrying: throttling and the 5xx family. A permissions problem is reported at once,
since retrying it only wastes the manager's hour.

## The contract

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/sessions` | What can be interviewed, and any session already open on it |
| `POST` | `/sessions` | Start a session: loads both artifacts, seeds the agenda, returns the notes |
| `GET` | `/sessions/{id}` | Status, coverage, the question on the table |
| `GET` | `/sessions/{id}/document` | The rendered notes, with the sequence they reflect |
| `GET` | `/sessions/{id}/changes` | The change log |
| `POST` | `/sessions/{id}/save` | Write the working copy now |
| `POST` | `/sessions/{id}/finish` | Mark complete; the card builds in the background |
| `GET` | `/sessions/{id}/transcript` | The conversation, joined to the changes it produced |
| `POST` | `/sessions/{id}/resume` | Put a saved session back on the air |
| `GET` | `/sessions/{id}/card` | Where the card build got to |
| `POST` | `/sessions/{id}/card/rebuild` | Write the card out again, same version |

The socket is `/ws/sessions/{id}` — one per session, a second is closed with
`connection_already_open`. Client frames are `message`, `edit`, `confirm`, `undo`, `ping`;
server frames are `document`, `transcript`, `ack`, `block_update`, `chat`, `proposal`,
`coverage`, `heartbeat`, `pong` and `error`. A `defer` frame sets a question aside with the
reason, which the card carries.

**The ack goes out before any model work begins** — that is what lets a line start settling on
screen the instant the manager stops typing, and there is a test that holds it. Everything
carrying state change carries `seq`, so a client can spot a gap. Connecting sends the whole
document first, so a reconnect catches up without a special path.

Identity is out of scope: the actor arrives in an `X-Actor` header from an upstream trusted
source, and `api/deps.py:current_actor` is the single seam where a real check belongs.

There is a dev-only harness at [interview_agent/dev/harness.html](interview_agent/dev/harness.html)
— two panes, the raw message stream, and buttons for every frame.

## The turn

```
intake ─┬─ direct edit ────────────────► propose ─► reflect ─► advance ─► end
        ├─ answer / correction ─► interpret ─► propose ─► reflect ─► advance ─► end
        ├─ lookup request ──────► lookup ──────────────────────────► advance ─► end
        └─ navigation / other ─────────────────────────────────────► advance ─► end
```

**A normal turn costs exactly two model calls** — `interpret` and `reflect`. Intake settles
the common cases by looking rather than asking: a direct edit arrives structurally tagged, an
empty turn is nothing, and a statement made while a question is on the table is an answer. The
model is reached for only when the text is genuinely ambiguous. A tagged edit costs one call
(the reflection); small talk costs none.

The agent proposes and never writes. `interpret` returns a `Change` with `seq is None`;
committing happens through the commit engine, which enforces the same scoping rule it always
has. An anchor the manager never mentioned becomes a question back, not a guess — and if the
model names a line that does not exist, the turn asks for clarification instead.

`propose` commits a clean single-line change outright and **interrupts** for anything else:
failed validation, more than one line, or a blast radius over the thresholds. The interrupt is
a real LangGraph one, checkpointed, so the manager's yes or no resumes the same turn. A
rejection consumes no sequence number.

`advance` asks the coverage policy what comes next. It never chooses.

## One model boundary

`adapters/llm_litellm.py` is the only file that imports `litellm`, and an architecture test
walks the source tree to keep it that way. Everything a model call needs to be safe lives
there: temperature zero, JSON output, validation against the caller's own Pydantic model, and
a clear split between what is worth retrying and what is not.

- **Transient failures** — timeouts, 429s, 5xx — are retried up to `IA_LLM_MAX_ATTEMPTS` with
  exponential backoff and jitter, waited through the injected clock so no test ever sleeps.
- **An unusable reply** gets exactly **one** repair attempt, with the validation errors
  appended, and is never retried beyond that. A model that cannot produce the shape twice
  will not produce it on the fifth attempt.

Prompts live in `agent/prompts/*.md`, each declaring its name, version and variables in a
header. Rendering checks the variables both ways — a missing one *and* an unexpected one both
fail before a model is called — and loading checks that every placeholder is declared and
every declared variable is used. Prompts are files so a change to one shows up in a diff.

Nothing downstream ever sees raw model output: `LLMResult.parsed` is already the caller's
model, which is what keeps generated text out of the notes.

## The agenda is code, not model

`core/coverage_policy.py` decides which question is asked next. The model interprets answers
and phrases questions; it never chooses one.

The agenda is seeded at session start from the notes and from what the workbook actually
says. A link the data fully confirms produces **no** question — an hour is too short to spend
confirming what can already be seen — while a link the data contradicts becomes a
`contradiction` question carrying the evidence:

```
[130 blocking] We read Weekly Sales as: "One row for every product sold in one shop in one
               week." Is that right, or is it not quite how you would put it?
[100 blocking] We could not work out what one row of Summary stands for. What does each
               row mean?
[ 80 blocking] We think weekly sales and product list belong together, but the figures do
               not quite agree. 47 product_code values are used in 'Weekly Sales' but
               missing from 'Product List'... Is that expected?
[ 50 optional] We could not work out how promotions and weekly sales relate to each other.
               Do they belong together, and how?
```

Priority is an explicit scoring function — `BASE_SCORES[kind] + 10 × dependents` — so a
table's meaning outranks any single link that touches it, and the ranking can be argued with
rather than guessed at. Ordering breaks ties on blocking, then priority, then anchor, then
id: the same state always yields the same question.

Coverage is counted blocking and non-blocking apart. `can_finish` means every blocking
question is answered *or* deliberately set aside — deferral needs a reason, which the model
card carries so the gap is explained rather than hidden.

The agenda is session state, so it moves through the same commit path as everything else, and
the same scoping rule applies: a change cannot settle a question on a line it did not name.

## Six lookups, and no seventh

`core/lookup.py` is a fixed surface, not query execution. The model picks one of six
operations and supplies arguments; it never composes anything, and every result is capped by
`IA_LOOKUP_MAX_RESULTS`.

| Operation | Answers |
|---|---|
| `list_missing_values` | which values in one column never appear in another |
| `count_rows` | how many rows, optionally matching given column values |
| `distinct_values` | the different values in a column |
| `column_summary` | how full a column is, how varied, what range it covers |
| `sample_rows` | a few example rows, the same ones every time |
| `find_duplicates` | which values appear on more than one row |

`LookupService.run(operation, arguments)` is the single entry point: an unknown operation, an
unexpected argument, or a missing one is refused with a readable message before anything runs.
Every result carries the numbers **and** a sentence ready to be said out loud:

```
47 product_code values are used in 'Weekly Sales' but never appear in 'Product List':
PRD-2291, PRD-2318, PRD-2404, PRD-2419, PRD-2450, and 42 more.
Three shop_code values appear on more than one row of 'Shops':
SH-014 (2 rows), SH-032 (2 rows), SH-088 (2 rows).
'net_sales' in 'Weekly Sales' is filled in on 1,077 of 1,100 rows, leaving 23 blank,
and holds 1,077 different values, running from 12.19 to 3,199.03.
```

## Validation reports; it never refuses

A check returns one of three outcomes — `passed`, `failed_with_evidence`,
`requires_confirmation` — and the commit engine decides what to do with it. A manager may
always override a failure: the claim commits, and the evidence it contradicts is recorded on
the change alongside the reason. The log therefore explains not just what was decided but
what was decided *against*.

Three families, all pure:

- **format** — does the value fit the kind of line it is going on? Shape and type only.
- **data** — does the workbook support the claim? Uniqueness, containment, blanks, columns.
  Each result carries the counts *and* a sentence the manager can argue with: *"Three
  shop_code values appear on two rows each in 'Shops': SH-014, SH-032, SH-088."*
- **blast radius** — how much would this remove? Above the thresholds, or if it would leave a
  section empty, the change needs an explicit yes before it can commit.

## The notes are generated, never written

`core/renderer.py` turns session state into a list of blocks — headings and addressable note
blocks — by a fixed template. It is a pure function with no model in the path, and a golden
snapshot plus a ten-run determinism test hold it to byte-identical output. A further test
asserts the rendered text contains none of `grain`, `foreign key`, `cardinality`, `schema`,
`join` or `primary key`: the manager reads business English or nothing.

## Architecture notes

The design rules in [PLAN.md](PLAN.md) section 0 are constraints, not preferences — a single
writer for all state mutation, deterministic rendering, the LLM proposing but never
committing, scoped commits, an agenda decided by code, and an append-only change log.

All I/O boundaries are `Protocol` classes; concrete adapters are injected. That is what makes
the upstream JSONs, storage and the LLM swappable and testable.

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

`details` and `client_ref` are present only when they apply.

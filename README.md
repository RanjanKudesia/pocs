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

**Phase 9 complete** — the model card in the template's shape, and the S3 storage adapter.
On top of Phases 1-8. Remaining: hardening (Phase 10).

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
`@pytest.mark.live_llm`, deselected by default; run it with `uv run pytest -m live_llm`.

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
  dev/           developer tooling, never imported by the service
fixtures/        static stand-ins for the upstream artifacts
tests/
  unit/          pure, fast
  integration/   wired through the app
  golden/        renderer snapshots
```

The remaining packages (`agent/`, `session/`, `api/`) arrive in later phases; see the layout
in [PLAN.md](PLAN.md#2-repository-layout).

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
| `POST` | `/sessions` | Start a session: loads both artifacts, seeds the agenda, returns the notes |
| `GET` | `/sessions/{id}` | Status, coverage, the question on the table |
| `GET` | `/sessions/{id}/document` | The rendered notes, with the sequence they reflect |
| `GET` | `/sessions/{id}/changes` | The change log |
| `POST` | `/sessions/{id}/save` | Write the working copy now |
| `POST` | `/sessions/{id}/finish` | Mark complete; the card builds in the background |
| `GET` | `/sessions/{id}/card` | Where the card build got to |

The socket is `/ws/sessions/{id}` — one per session, a second is closed with
`connection_already_open`. Client frames are `message`, `edit`, `confirm`, `undo`, `ping`;
server frames are `document`, `ack`, `block_update`, `chat`, `proposal`, `coverage`, `pong`
and `error`.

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

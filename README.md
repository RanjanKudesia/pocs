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

**Phase 2 complete** — the commit engine (the single writer), the append-only change log,
the working copy, autosave and the session registry, on top of Phase 1's domain model and
deterministic renderer. No validation rules, no API, no LLM.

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
  core/          the commit engine, graph mapping, the deterministic renderer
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

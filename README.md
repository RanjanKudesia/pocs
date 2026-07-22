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

**Phase 0 complete** — scaffold, tooling, settings, logging, error hierarchy, health endpoint.
No domain logic yet.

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
tests/
  unit/          pure, fast
  integration/   wired through the app
```

The remaining packages (`domain/`, `core/`, `ports/`, `adapters/`, `agent/`, `session/`,
`api/`) arrive in later phases; see the layout in [PLAN.md](PLAN.md#2-repository-layout).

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

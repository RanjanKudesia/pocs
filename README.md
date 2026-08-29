# refinement

The **model-card refinement service**: an agentic backend (LangGraph + LiteLLM)
where a human refines a category's `MODEL_CARD.json` through chat, driven by
validation reports from a separately-built FE. Full design: [PLAN.md](PLAN.md).

Orphan branch of [pocs](https://github.com/RanjanKudesia/pocs) — shares no
history with `main` or the other POCs.

## Status

Build order (PLAN.md §8): **phases 1–2 complete and green.**

| Phase | | |
|---|---|---|
| 1 | Patch engine — dry-run / apply / undo / revert / diff / checkpoint, append-only audit | ✅ |
| 2 | Sessions + REST + DynamoDB — optimistic locking, idempotency keys, checkpoint lock | ✅ |
| 3 | WS chat, plain LLM (LiteLLM), degraded mode | next |
| 4 | LangGraph agent + toolbelt + MCQ interrupts + convergence guard | — |
| 5 | Hardening + observability + evals | — |

```
ruff format --check .   clean
ruff check .            clean
mypy (strict)           23 files, no issues
pytest                  67 passed
```

## Run

Requires Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra dev
uv run pytest                                   # full suite (moto covers DynamoDB)
uv run uvicorn refinement.api.main:app --reload # dev server, in-memory store
```

DynamoDB backend:

```bash
REFINEMENT_STORE_BACKEND=dynamo \
REFINEMENT_DYNAMO_TABLE=refinement \
REFINEMENT_AWS_ENDPOINT_URL=http://localhost:8000 \  # omit for real AWS
uv run uvicorn refinement.api.main:app
```

All settings are env vars with the `REFINEMENT_` prefix — see
[refinement/config.py](refinement/config.py).

## Layout

```
refinement/engine/   RFC 6902 patch engine (pure, no I/O)     PLAN.md §4.1
refinement/store/    session stores: memory + DynamoDB        PLAN.md §7.3
refinement/api/      FastAPI REST surface                     PLAN.md §7.1
fixtures/            placeholder MODEL_CARD / CATEGORY_DATA   PLAN.md §4.3
tests/               67 tests; the store suite runs against both backends
```

## Licence

MIT — see [LICENSE](LICENSE).

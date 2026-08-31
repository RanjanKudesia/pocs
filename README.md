# refinement

The **model-card refinement service**: an agentic backend (LangGraph + LiteLLM)
where a human refines a category's `MODEL_CARD.json` through chat, driven by
validation reports from a separately-built FE. Full design: [PLAN.md](PLAN.md).

Orphan branch of [pocs](https://github.com/RanjanKudesia/pocs) — shares no
history with `main` or the other POCs.

## Status

Build order (PLAN.md §8): **all five phases complete and green** against the
placeholder fixtures. The remaining work is the development boundary itself:
when the real `MODEL_CARD.json` arrives — swap fixtures, implement
`RealCardAdapter`, tune prompts, add the eval suite (PLAN.md §8).
**[HANDOFF.md](HANDOFF.md) is the work ledger for the next session**: the
ranked remaining work, honest gap list, and the phase-2 data-refinement
design (groundwork present, deliberately not enabled).

| Phase | | |
|---|---|---|
| 1 | Patch engine — dry-run / apply / undo / revert / diff / checkpoint, append-only audit | ✅ |
| 2 | Sessions + REST + DynamoDB — optimistic locking, idempotency keys, checkpoint lock | ✅ |
| 3 | WS chat — typed envelopes, streaming, turn serialization, LiteLLM client with bounded retries + degraded mode | ✅ |
| 4 | LangGraph agent — intake/draft/check/apply graph, MCQ proposals that survive restarts, bounded self-correction, oscillation guard, escalation, injection fencing | ✅ |
| 5 | Hardening — report-item tracking across validations, per-turn structured logs, token metrics, size limits, broadcasts | ✅ |

```
ruff format --check .   clean
ruff check .            clean
mypy (strict)           38 files, no issues
pytest                  126 passed
```

Chat runs **degraded-unavailable** until a LiteLLM proxy is configured
(`REFINEMENT_LITELLM_BASE_URL` + `REFINEMENT_LITELLM_API_KEY`) — WS connects
and REST works fully; turns return `llm_unavailable`.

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
refinement/engine/   RFC 6902 patch engine (pure, no I/O)       PLAN.md §4.1
refinement/store/    session stores: memory + DynamoDB          PLAN.md §7.3
refinement/adapter.py  the adapter seam + impact/oscillation    PLAN.md §4.3, §5.1–5.2
refinement/llm/      LiteLLM proxy client + FakeLlm             PLAN.md §4.5
refinement/agent/    LangGraph turn graph, prompts, TurnService PLAN.md §5–6
refinement/api/      FastAPI REST + WebSocket surface           PLAN.md §7.1–7.2
fixtures/            placeholder MODEL_CARD / CATEGORY_DATA     PLAN.md §4.3
tests/               126 tests; store suite runs against both backends,
                     agent + WS suites run on a scripted FakeLlm
```

## WebSocket protocol (summary)

Connect to `/sessions/{id}/ws`. Every server frame carries a per-connection
`seq`. Client sends `user_message {text}` and
`proposal_answer {proposal_id, option_id | text}`; server sends `state`,
`assistant_delta`/`assistant_message`, `proposal`, `patch_applied`,
`checkpoint_created`, `report_received`, `report_updated`, `error`. The
connect snapshot includes any pending MCQ, so reconnects resume cleanly —
full shapes in [refinement/api/ws.py](refinement/api/ws.py).

**Rendering:** assistant `text` and proposal `question` are **markdown** —
tables, code blocks, headers, lists. The FE should render them like a Claude
chat reply, streaming `assistant_delta` frames into the same bubble. The agent
is deliberately conversational: casual messages get a natural human reply, not
a canned redirect.

## Licence

MIT — see [LICENSE](LICENSE).

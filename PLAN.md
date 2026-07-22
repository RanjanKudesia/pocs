# Interview Agent — Build Plan

**This document is the brief. Read it fully before writing any code.**

You are building the Interview Agent service inside the existing `interview agent/` folder. Work **phase by phase**. Do not skip ahead. At the end of each phase, run the full quality gate and **stop for review** before starting the next.

---

## 0. Context

### What this is

An Excel workbook belonging to one product category has already been processed by two upstream steps:

1. **Extraction** produced `JSON 1` — every table in the workbook as structured data.
2. **Logic enrichment** produced `JSON 2` — an inferred relationship graph describing how those tables connect and what they appear to mean.

Both are machine-inferred and imperfect. This service runs a **single one-hour session** with the human category manager to confirm, correct and complete that understanding. What it produces is a **model card** — the agreed set of meanings — which a downstream answering agent will later use.

### The screen it serves

Two panes. Left is **the notes** (a readable rendering of the current understanding, editable line by line). Right is **the conversation** with the agent. Both are views of one server-side state.

### What you are building

The **backend service**: FastAPI + LangGraph + LiteLLM. The React frontend is built by another team — you build the API and WebSocket contract they consume, plus a minimal dev-only HTML harness so the backend can be exercised manually.

### Non-negotiable design rules

These are architectural constraints, not preferences. Violating them is a bug.

| Rule | Meaning |
|---|---|
| **Single writer** | All mutations — from chat, from direct edit, from the agent — go through one commit path and receive a monotonic sequence number. Nothing else writes to session state. |
| **Deterministic rendering** | The notes are generated from state by a fixed template. No LLM output is ever placed into the notes directly. |
| **LLM proposes, never commits** | The agent produces proposed changes. The commit engine decides and records. |
| **Scoped commits** | A change may only touch the anchors it explicitly names. No cascading edits, no cleanup of neighbours. |
| **Agenda is code, not model** | Which question is asked next is decided by the coverage policy. The LLM only interprets and phrases. |
| **Append-only change log** | State is the fold of an ordered change log. Undo appends an inverse entry; nothing is deleted from the log. |
| **One session, one version** | Saving during a session updates that version in place. Only finishing mints a version. Sessions are started manually and never resumed. |

---

## 1. Engineering standards

Apply these throughout. Do not defer them to a later phase.

### Toolchain

- **Python 3.12**
- **uv** for dependency and venv management (`pyproject.toml`, `uv.lock` committed)
- **FastAPI** + **uvicorn**
- **Pydantic v2** for all models and settings (`pydantic-settings`)
- **LangGraph** for agent orchestration
- **LiteLLM** for all model calls — never call a provider SDK directly
- **pytest** + **pytest-asyncio** + **pytest-cov** + **hypothesis** (for the commit engine only)
- **ruff** (lint + format, replaces black/isort)
- **mypy** in strict mode
- **structlog** for structured JSON logging
- **pre-commit** wiring ruff, mypy and a test subset

### Code standards

- Full type annotations. `mypy --strict` must pass with zero ignores; if an ignore is unavoidable, it carries a comment explaining why.
- No bare `Any`. No `# type: ignore` without justification.
- All I/O boundaries defined as `Protocol` classes (ports). Concrete implementations (adapters) are injected. This is what makes the upstream JSONs, storage and the LLM swappable and testable.
- No business logic in route handlers — routes parse, delegate, serialise.
- All datetimes UTC and timezone-aware. Never `datetime.now()` without tz.
- Every module has a docstring stating its single responsibility.
- Errors: one exception hierarchy rooted at `InterviewAgentError`, mapped to a consistent HTTP/WS error envelope at the boundary.
- Configuration from environment via a single `Settings` object. No `os.getenv` scattered through the code. No secrets in source or fixtures.

### Logging and observability

- structlog, JSON output, one correlation ID per session and one per turn, bound to the logger context.
- Log every commit at INFO with: session id, sequence number, anchors touched, origin (`chat` / `direct_edit` / `system`).
- Log every LLM call with: model, latency, token counts, cost if LiteLLM reports it, and whether the response validated first time.
- Never log full note content or workbook values at INFO — only anchors and counts. Full payloads at DEBUG only.

### Testing standards

- **Never call a real LLM in a test.** The `LLMPort` fake is used everywhere. A single opt-in marker (`@pytest.mark.live_llm`, deselected by default) may exercise the real path.
- **Never hit real AWS in a test.** The `StoragePort` has a local filesystem adapter used by all tests.
- Test naming: `test_<unit>_<condition>_<expected>`.
- Arrange–Act–Assert with blank-line separation.
- Fixtures in `conftest.py` at the appropriate level; no cross-test state.
- Coverage gate: **≥ 90% on `interview_agent/core/`**, ≥ 80% overall. The commit engine, validators and renderer are the highest-value targets — they are pure and should be near 100%.
- Snapshot tests for the renderer (`syrupy` or committed golden files).

### Quality gate — run at the end of every phase

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy --strict interview_agent
uv run pytest -q --cov=interview_agent --cov-report=term-missing --cov-fail-under=80
```

All four must pass. Then stop and summarise what was built before continuing.

---

## 2. Repository layout

Build this structure inside the existing folder.

```
interview agent/
├── pyproject.toml
├── uv.lock
├── .env.example
├── .pre-commit-config.yaml
├── README.md
├── PLAN.md                          # this document
├── interview_agent/
│   ├── __init__.py
│   ├── main.py                      # FastAPI app factory + lifespan
│   ├── settings.py                  # pydantic-settings
│   ├── logging.py                   # structlog configuration
│   ├── errors.py                    # exception hierarchy
│   │
│   ├── domain/                      # pure, no I/O, no framework imports
│   │   ├── __init__.py
│   │   ├── anchors.py               # Anchor type + parsing/formatting
│   │   ├── notes.py                 # Note, NoteState, NoteKind
│   │   ├── changes.py               # Change, ChangeOrigin, ChangeLog
│   │   ├── session.py               # Session, SessionStatus
│   │   ├── questions.py             # Question, QuestionState, priority
│   │   ├── coverage.py              # coverage calculation rules
│   │   └── evidence.py              # Evidence attached to validation results
│   │
│   ├── core/                        # application logic, pure where possible
│   │   ├── __init__.py
│   │   ├── commit.py                # THE single writer
│   │   ├── renderer.py              # state -> note blocks (deterministic)
│   │   ├── validation/
│   │   │   ├── __init__.py
│   │   │   ├── format.py            # shape/type checks
│   │   │   ├── data.py              # checks against JSON 1
│   │   │   └── blast_radius.py      # mass-deletion guard
│   │   ├── coverage_policy.py       # what is open, what to ask next
│   │   └── card_builder.py          # notes -> model card
│   │
│   ├── ports/                       # Protocols only, zero implementation
│   │   ├── __init__.py
│   │   ├── storage.py               # StoragePort
│   │   ├── graph_source.py          # GraphSourcePort  (JSON 2)
│   │   ├── data_source.py           # DataSourcePort   (JSON 1)
│   │   ├── card_sink.py             # CardSinkPort     (model card out)
│   │   └── llm.py                   # LLMPort
│   │
│   ├── adapters/
│   │   ├── __init__.py
│   │   ├── storage_local.py         # filesystem, used in dev + tests
│   │   ├── storage_s3.py            # boto3, later phase
│   │   ├── graph_fixture.py         # reads the static JSON 2 fixture
│   │   ├── data_fixture.py          # reads the static JSON 1 fixture
│   │   ├── card_fixture.py          # writes the static-shaped model card
│   │   └── llm_litellm.py           # the only place litellm is imported
│   │
│   ├── agent/                       # LangGraph
│   │   ├── __init__.py
│   │   ├── state.py                 # graph state TypedDict
│   │   ├── graph.py                 # node wiring
│   │   ├── nodes/
│   │   │   ├── intake.py
│   │   │   ├── interpret.py
│   │   │   ├── lookup.py
│   │   │   ├── propose.py
│   │   │   ├── reflect.py
│   │   │   └── advance.py
│   │   └── prompts/                 # one .md per prompt, versioned
│   │
│   ├── session/
│   │   ├── __init__.py
│   │   ├── registry.py              # in-memory active sessions
│   │   ├── working_copy.py          # held state + dirty flag
│   │   └── autosave.py              # the 2-minute task
│   │
│   ├── api/
│   │   ├── __init__.py
│   │   ├── deps.py                  # dependency wiring
│   │   ├── rest.py                  # session lifecycle
│   │   ├── ws.py                    # the turn channel
│   │   └── schemas.py               # request/response/WS message models
│   │
│   └── dev/
│       └── harness.html             # dev-only manual test page
│
├── fixtures/
│   ├── json1_extraction.json        # STATIC — stand-in for upstream
│   ├── json2_relationship_graph.json# STATIC — stand-in for upstream
│   └── model_card.template.json     # STATIC — shape only, with references
│
└── tests/
    ├── conftest.py
    ├── unit/
    ├── integration/
    ├── e2e/
    └── fakes/
        ├── fake_llm.py
        ├── fake_storage.py
        └── fake_clock.py
```

---

## 3. External artifacts — treat as opaque

`JSON 1`, `JSON 2` and the model card are produced and consumed by other parts of the system. **Their real schemas are not yours to define.** You will:

- Create small, realistic **static fixture files** for each.
- Access them **only** through the `GraphSourcePort`, `DataSourcePort` and `CardSinkPort` protocols.
- Keep an explicit **adapter layer** that maps the fixture shape into your internal domain model, so swapping in the real schema later touches exactly one file per artifact.

### `fixtures/json2_relationship_graph.json`

Use the beverages example. Six tables (weekly sales, product list, shops, targets, promotions, summary), a handful of relationships with varying confidence, and at least: one confirmed-by-data link, one partial link (~96% match), one link with no shared key, one table whose meaning is unknown.

### `fixtures/json1_extraction.json`

The same six tables with **enough real rows to make validation meaningful** — roughly 40–60 rows per table is plenty. It must contain, deliberately:

- a column that is genuinely unique (a valid key)
- a column with duplicates that looks like it should be unique (three repeated shop codes)
- 47 product codes present in sales but absent from the product list
- a numeric column with nulls

These are the fixtures the validators are tested against.

### `fixtures/model_card.template.json`

**Static. Do not design its internals.** Create a minimal, clearly-marked placeholder showing only:

- a small identity block (category, version, created timestamp)
- a `meanings` array — inline content
- a `references` array — entries of the shape `{"ref_id": "...", "kind": "...", "pointer": "..."}` where `pointer` is an opaque string standing in for a DynamoDB item key

`CardSinkPort.write()` produces a document of this shape. Nothing downstream is being built here — the card builder's job is to fill the template shape and hand it to the sink.

---

## 4. Development phases

Each phase lists: **goal**, **deliverables**, **design notes**, **test cases**, **definition of done**, and **do not build yet**.

---

### Phase 0 — Scaffold and tooling

**Goal.** A repository that lints, type-checks, tests and runs, with nothing in it yet.

**Deliverables**
- `pyproject.toml` with all dependencies pinned via uv
- `ruff`, `mypy --strict`, `pytest` configured in `pyproject.toml`
- `.pre-commit-config.yaml`
- `settings.py` with `Settings(BaseSettings)` covering: environment, log level, storage root, fixture paths, LLM model name, LLM timeout, autosave interval seconds
- `.env.example` documenting every setting
- `logging.py` configuring structlog with JSON output and correlation-ID support
- `errors.py` with the exception hierarchy
- `main.py` exposing `create_app()` and a `GET /health` returning version and status
- `README.md`: how to install, run, test

**Test cases**
1. `test_health_returns_ok` — 200, body contains `status` and `version`.
2. `test_settings_loads_from_env` — a monkeypatched env var is reflected in `Settings()`.
3. `test_settings_missing_required_raises` — omitting a required setting raises a validation error with a readable message.
4. `test_logger_emits_json` — captured log line parses as JSON and contains the bound correlation id.

**Definition of done.** Quality gate green. `uv run uvicorn interview_agent.main:app` starts and `/health` responds.

**Do not build yet.** Any domain logic.

---

### Phase 1 — Domain model, adapters, renderer

**Goal.** Load the static graph fixture and render deterministic, readable notes from it. No mutation, no session, no API.

**Deliverables**

*Domain (`domain/`, pure — no imports from `api`, `adapters`, `agent`)*
- `Anchor` — an addressable location, e.g. `weekly_sales.meaning`, `rel.sales_to_products.status`. Implement `parse()` / `__str__()`. Anchors are the vocabulary the whole system speaks; get them right here.
- `NoteKind` — `grain | measure_definition | exclusion | relationship | rule | free_note`
- `NoteState` — `confirmed | unsure | open | set_aside`
- `Note` — anchor, kind, state, business-language text, provenance, confidence, optional evidence, optional free text from the manager
- `SessionState` — the collection of notes plus metadata; immutable-by-convention, mutated only via the commit engine in Phase 2

*Ports and adapters*
- `GraphSourcePort.load(category_id) -> RawGraph`
- `graph_fixture.py` reading `fixtures/json2_relationship_graph.json`
- A **mapper** converting `RawGraph` into `list[Note]`. This is the isolation layer for the real schema later.

*Renderer (`core/renderer.py`)*
- Pure function: `render(state: SessionState) -> RenderedDocument`
- Output is a structured list of blocks — section headings and note blocks, each carrying its anchor and state — **not** an HTML string. The frontend styles it.
- Business language only. `"Each row is one product, in one shop, for one week."` Never `grain: sku × store × week`.
- Grouped: overall → per sheet → per table → lines.

**Design notes**
- The renderer must be **totally deterministic**: same state in, byte-identical output. Enforce it with a snapshot test.
- No LLM anywhere in this phase.

**Test cases**
1. `test_anchor_roundtrip` — `Anchor.parse(str(a)) == a` for a representative set.
2. `test_anchor_rejects_malformed` — parametrised invalid strings raise `InvalidAnchorError`.
3. `test_mapper_produces_note_per_table_meaning` — six tables in, six grain notes out.
4. `test_mapper_maps_confidence_to_state` — high confidence → `unsure` (not `confirmed`; nothing is confirmed until a human says so), missing meaning → `open`. **Assert explicitly that no note arrives in `confirmed` state from the mapper.**
5. `test_mapper_preserves_evidence` — the 96% match figure survives into the note.
6. `test_render_is_deterministic` — render twice, assert identical.
7. `test_render_snapshot` — golden file comparison.
8. `test_render_groups_by_sheet` — block ordering matches sheet ordering in the fixture.
9. `test_render_contains_no_technical_vocabulary` — assert the rendered text contains none of a banned-word list (`grain`, `foreign key`, `cardinality`, `schema`, `join`, `primary key`). This is a real guardrail, keep it.
10. `test_render_includes_anchor_for_every_note_block` — every block is addressable.

**Definition of done.** A script or test prints the rendered notes for the fixture and they read like plain English.

**Do not build yet.** Mutation, sessions, validation, API.

---

### Phase 2 — Commit engine, working copy, persistence

**Goal.** The single-writer core, plus save and autosave. Still no API, no LLM.

**Deliverables**
- `domain/changes.py` — `Change` (id, seq, anchors, before, after, origin, actor, timestamp, reason), `ChangeOrigin` enum, `ChangeLog` (append-only)
- `core/commit.py` — `CommitEngine`:
  - `propose(change) -> ProposalResult` (validated, not yet applied)
  - `commit(change) -> CommitResult` (assigns seq, appends to log, applies to state)
  - `undo(change_id) -> CommitResult` (appends an inverse change; never removes)
  - enforces **scoping**: raises `UnscopedChangeError` if the change would touch an anchor it did not name
  - assigns strictly monotonic sequence numbers
- `session/working_copy.py` — holds `SessionState` + `ChangeLog` + `dirty` flag + `last_saved_at`
- `ports/storage.py` + `adapters/storage_local.py` — `save(key, document)`, `load(key)`, `exists(key)`
- `session/autosave.py` — an asyncio task that persists the working copy every N seconds **only when dirty**, with the interval from settings
- `session/registry.py` — in-memory map of active sessions, with `create`, `get`, `close`. Enforce **one active session per category**.

**Design notes**
- The change log is the truth; `SessionState` is a materialised fold. Provide `ChangeLog.fold(initial_state) -> SessionState` and use it in a test to prove the two never diverge.
- Autosave must be cancellable and must not fire during shutdown mid-write. Use `asyncio.Lock` around persistence.
- Inject the clock (`ClockPort`) so autosave timing is testable without sleeping.
- Sessions are **not resumable**. `create` on a category with an existing unfinished session either resumes-as-new-version or errors — implement as: raises `SessionAlreadyActiveError`.

**Test cases**
1. `test_commit_assigns_monotonic_sequence` — 100 commits produce 1..100 with no gaps.
2. `test_commit_appends_to_log` — log length increments; earlier entries unchanged.
3. `test_fold_equals_applied_state` — apply N random changes, then fold the log from scratch; states are equal. **Use hypothesis for this one.**
4. `test_commit_rejects_unscoped_change` — a change declaring anchor A but mutating B raises `UnscopedChangeError` and state is untouched.
5. `test_undo_appends_inverse_not_deletion` — log grows by one, state reverts, original entry still present.
6. `test_undo_of_undo_restores` — round trip.
7. `test_working_copy_marks_dirty_on_commit` — dirty False → commit → dirty True.
8. `test_autosave_skips_when_clean` — advance the fake clock past the interval with no changes; storage was never called.
9. `test_autosave_persists_when_dirty` — commit, advance clock, assert exactly one save and `dirty` back to False.
10. `test_autosave_does_not_overlap` — two intervals elapse while a slow save is in flight; assert only one concurrent save.
11. `test_manual_save_persists_and_clears_dirty`.
12. `test_registry_rejects_second_session_for_same_category` — raises `SessionAlreadyActiveError`.
13. `test_registry_isolates_sessions_across_categories`.
14. `test_saved_document_roundtrips` — save then load reproduces an equal working copy.

**Definition of done.** Quality gate green, `core/commit.py` at or near 100% coverage.

**Do not build yet.** Validation rules, API, agent.

---

### Phase 3 — Validation

**Goal.** Every proposed change is checked before it can commit. All three check families, all pure.

**Deliverables**

`core/validation/format.py`
- Does the value fit the note kind? A grain is a non-empty sentence; a relationship references two known tables; a state is a valid enum member; text length within bounds.

`core/validation/data.py` (needs `DataSourcePort`)
- `check_uniqueness(table, column)` — is a claimed key actually unique?
- `check_containment(from_table, from_col, to_table, to_col)` — what proportion of values are present in the target?
- `check_column_exists(table, column)`
- `check_non_null(table, column)`
- Each returns a `ValidationResult` carrying `passed`, a human-readable message, and `Evidence` (the actual counts and up to N example values).

`core/validation/blast_radius.py`
- Computes how much a change would remove: notes deleted, sections cleared, proportion of the document affected.
- Thresholds from settings. Above threshold → `requires_confirmation=True` with a message naming what would be lost.

`ports/data_source.py` + `adapters/data_fixture.py`
- Reads `fixtures/json1_extraction.json`. Loaded once per session and held.

**Design notes**
- Validation **never blocks** a human decision. It returns one of: `passed`, `failed_with_evidence`, `requires_confirmation`. The commit engine decides what to do with that. A manager override commits with the evidence recorded alongside.
- Keep the evidence message business-readable: *"three shop codes appear on two rows each: SH-014, SH-032, SH-088"*, not a stack of statistics.

**Test cases**

*Format*
1. `test_format_rejects_empty_grain`
2. `test_format_rejects_unknown_table_in_relationship`
3. `test_format_rejects_invalid_state_value`
4. `test_format_accepts_valid_note` — parametrised across all note kinds.
5. `test_format_rejects_text_over_limit`

*Data*
6. `test_uniqueness_passes_for_genuine_key` — the product-code column in the product list.
7. `test_uniqueness_fails_for_duplicated_column` — shop codes; assert the evidence names all three duplicates.
8. `test_containment_full_match_returns_100_percent`
9. `test_containment_partial_match_reports_missing_count` — asserts exactly 47.
10. `test_containment_evidence_caps_examples` — with 47 missing, evidence lists at most N and says how many more.
11. `test_check_column_exists_false_for_unknown_column`
12. `test_non_null_reports_null_count`
13. `test_data_checks_are_pure` — running twice yields equal results; no mutation of the source.

*Blast radius*
14. `test_single_note_edit_is_below_threshold`
15. `test_clearing_a_whole_section_requires_confirmation` — message names the section and count.
16. `test_deleting_majority_of_document_requires_confirmation`
17. `test_blast_radius_threshold_read_from_settings` — changing the setting changes the outcome.

*Integration with commit*
18. `test_commit_records_evidence_on_override` — a change that failed data validation, committed with `override_reason`, stores both the claim and the contradicting evidence.
19. `test_commit_blocked_until_confirmation_for_high_blast_radius`.

**Definition of done.** Validation package at ≥95% coverage.

---

### Phase 4 — Lookup capability

**Goal.** The agent can answer questions about the workbook, not only ask them.

**Deliverables**
- `core/lookup.py` — a small, **explicitly enumerated** set of read-only operations over `DataSourcePort`:
  - `list_missing_values(from_table, from_col, to_table, to_col, limit)`
  - `count_rows(table, filters)`
  - `distinct_values(table, column, limit)`
  - `column_summary(table, column)` — nulls, distinct count, min/max, examples
  - `sample_rows(table, n)`
  - `find_duplicates(table, column, limit)`
- Every result carries the numbers **and** a plain-English rendering suitable for the chat.

**Design notes**
- This is a fixed API surface, not arbitrary query execution. The LLM selects an operation and arguments; it never composes a query. Everything is bounded and read-only.
- Enforce result limits from settings so no lookup can return a huge payload into the conversation.

**Test cases**
1. `test_list_missing_values_returns_47` — and the plain-English rendering mentions 47.
2. `test_list_missing_values_respects_limit`
3. `test_count_rows_no_filter_returns_total`
4. `test_count_rows_with_filter`
5. `test_distinct_values_capped_at_limit`
6. `test_column_summary_reports_nulls_and_range`
7. `test_sample_rows_is_deterministic_with_seed`
8. `test_find_duplicates_returns_the_three_shop_codes`
9. `test_lookup_on_unknown_table_raises_readable_error`
10. `test_lookup_never_mutates_source`
11. `test_all_lookups_have_plain_english_rendering` — iterate the registered operations; assert each result exposes a non-empty human-readable string.

---

### Phase 5 — Questions and coverage

**Goal.** The system knows what is still open, what to ask next, and when the session can finish. No LLM.

**Deliverables**
- `domain/questions.py` — `Question` (id, anchor it resolves, kind, prompt seed, priority, state), states `open | answered | deferred`
- `core/coverage_policy.py`:
  - `open_items(state) -> list[Question]`
  - `next_question(state) -> Question | None` — deterministic ordering
  - `coverage(state) -> Coverage` — blocking and non-blocking, as counts and percentages
  - `can_finish(state) -> bool` — blocking complete
- Question seeding on session start from: notes in `open` state, notes in `unsure` state, and mismatches between the graph and the data checks.

**Design notes**
- **Priority is code, not model.** Rank by dependency weight: a measure definition that many notes depend on outranks a single relationship detail. Implement as an explicit, testable scoring function.
- Deferring requires a reason and keeps the item marked in the final card.
- New questions may be enqueued mid-session when an answer opens a gap. The queue is state, not a fixed script.

**Test cases**
1. `test_seed_creates_question_for_every_open_note`
2. `test_seed_creates_question_for_graph_data_mismatch` — the 96% link produces a question.
3. `test_seed_creates_no_question_for_fully_confirmed_link` — the 100% link is never asked about.
4. `test_next_question_is_deterministic` — same state, same question, ten times.
5. `test_higher_dependency_question_ranks_first`
6. `test_answering_question_marks_it_answered_and_advances`
7. `test_deferring_requires_reason` — raises without one.
8. `test_deferred_question_excluded_from_next_but_present_in_coverage`
9. `test_new_question_can_be_enqueued_midsession`
10. `test_coverage_counts_blocking_and_nonblocking_separately`
11. `test_can_finish_false_while_blocking_open`
12. `test_can_finish_true_when_blocking_complete_with_nonblocking_open`
13. `test_coverage_percentage_boundaries` — 0 items, all open, all complete.

---

### Phase 6 — LLM layer

**Goal.** A single, well-tested LiteLLM boundary with structured output and a fake for tests.

**Deliverables**

`ports/llm.py`
```python
class LLMPort(Protocol):
    async def complete(
        self,
        *,
        prompt_name: str,
        variables: Mapping[str, Any],
        response_model: type[BaseModel],
        timeout_s: float | None = None,
    ) -> LLMResult: ...
```

`adapters/llm_litellm.py` — **the only file in the repository that imports `litellm`.**
- Model, base URL, API key, temperature and timeout from settings. Temperature **0** everywhere.
- `litellm.acompletion` with JSON-mode / response-format where the model supports it.
- Validate the response against `response_model`. On validation failure, **one** repair attempt with the validation error appended; on a second failure, raise `LLMResponseInvalidError`.
- Retry only on transient errors (timeout, 429, 5xx) with bounded exponential backoff and jitter. Never retry a validation failure more than the one repair.
- Record latency, tokens and cost on `LLMResult`; log them.

`agent/prompts/` — one markdown file per prompt, loaded by name, with a version header. Prompts are **files, not string literals**, so they can be diffed and reviewed.

`tests/fakes/fake_llm.py` — a scripted fake: queue responses, assert on prompts received, simulate malformed output, timeouts and rate limits.

**Design notes**
- Prompts render with an explicit variable allowlist. Fail loudly on a missing variable rather than producing a half-filled prompt.
- Never put raw workbook values into a prompt beyond a small, capped sample.

**Test cases**
1. `test_valid_response_parses_into_model`
2. `test_malformed_json_triggers_single_repair_then_succeeds`
3. `test_repeated_malformed_json_raises` — asserts exactly two calls, no more.
4. `test_timeout_retries_then_raises_after_limit`
5. `test_rate_limit_retried_with_backoff` — assert backoff was applied via the fake clock.
6. `test_validation_error_is_not_retried_as_transient`
7. `test_prompt_missing_variable_raises_before_any_call`
8. `test_prompt_loaded_from_file_and_version_recorded`
9. `test_result_records_latency_and_tokens`
10. `test_temperature_is_zero` — asserts on the kwargs passed to litellm.
11. `test_no_module_outside_adapter_imports_litellm` — walk the source tree and assert; this is a genuine architecture test worth keeping.

---

### Phase 7 — LangGraph agent

**Goal.** Wire the conversation. The agent interprets, looks up, proposes and reflects — and never writes.

**Deliverables**

`agent/state.py` — the graph state: session id, incoming turn, classification, proposed change, validation result, lookup result, outgoing message, focus anchor.

`agent/nodes/`
- `intake` — classify the turn: `answer | correction | direct_edit | lookup_request | navigation | other`. **Deterministic pre-checks first** (a direct edit arrives structurally tagged and never touches the LLM); LLM only for genuinely ambiguous free text.
- `interpret` — free text → a proposed `Change` naming specific anchors. Structured output. Anchors are validated against known anchors; unknown anchor → clarification, never a guess.
- `lookup` — select and execute one enumerated lookup operation; return the plain-English rendering.
- `propose` — decide whether this needs explicit confirmation (validation failed, multi-anchor, or high blast radius). If so, **interrupt**.
- `reflect` — one-line statement of what changed, plus the focus anchor for the frontend to highlight.
- `advance` — ask the coverage policy for the next question. Never chooses on its own.

`agent/graph.py` — wiring, with a checkpointer (in-memory is sufficient given no resume) and `interrupt` at the confirmation gate.

**Design notes**
- Exactly **two** LLM calls in a normal turn: `interpret` and `reflect`. If a turn is making more, something is wrong.
- `interpret` returns proposals only. Committing happens outside the graph, through the commit engine.
- Every node is independently testable with the fake LLM and fake ports.

**Test cases**
1. `test_direct_edit_bypasses_llm` — assert the fake LLM was never called.
2. `test_intake_classifies_lookup_request`
3. `test_intake_classifies_answer_to_open_question`
4. `test_interpret_produces_change_naming_expected_anchor`
5. `test_interpret_unknown_anchor_asks_for_clarification` — no change proposed.
6. `test_interpret_never_names_unnamed_anchors` — feed a message mentioning one table; assert the proposal touches only that table's anchors.
7. `test_lookup_node_returns_plain_english`
8. `test_propose_interrupts_on_failed_validation`
9. `test_propose_interrupts_on_multi_anchor_change`
10. `test_propose_commits_directly_on_clean_single_anchor_change`
11. `test_interrupt_resume_with_approval_commits`
12. `test_interrupt_resume_with_rejection_discards` — state unchanged, sequence number not consumed.
13. `test_reflect_returns_single_line_and_focus_anchor`
14. `test_advance_returns_next_question_from_policy` — assert the policy was consulted, not the LLM.
15. `test_full_turn_makes_exactly_two_llm_calls`
16. `test_llm_failure_surfaces_readable_error_and_leaves_state_unchanged`

---

### Phase 8 — API and WebSocket

**Goal.** The contract the React frontend consumes.

**Deliverables**

*REST (`api/rest.py`)*
| Method | Path | Purpose |
|---|---|---|
| `POST` | `/sessions` | Start a session for a category. Loads graph + data, seeds questions, returns session id and initial rendered document |
| `GET` | `/sessions/{id}` | Current status, coverage, last saved time |
| `GET` | `/sessions/{id}/document` | Full rendered notes |
| `GET` | `/sessions/{id}/changes` | The change log |
| `POST` | `/sessions/{id}/save` | Manual save progress |
| `POST` | `/sessions/{id}/finish` | Mark complete immediately; schedule card build |
| `GET` | `/sessions/{id}/card` | Card status and location once built |

*WebSocket (`api/ws.py`)* — `/ws/sessions/{id}`

Client → server:
```
{"type": "message",      "client_ref": "...", "text": "..."}
{"type": "edit",         "client_ref": "...", "anchor": "...", "value": "...", "state": "..."}
{"type": "confirm",      "client_ref": "...", "proposal_id": "...", "approved": true, "reason": "..."}
{"type": "undo",         "client_ref": "...", "change_id": "..."}
{"type": "ping"}
```

Server → client:
```
{"type": "ack",          "client_ref": "...", "status": "received"}
{"type": "block_update", "seq": 42, "anchor": "...", "block": {...}, "settled": true}
{"type": "chat",         "text": "...", "focus_anchor": "..."}
{"type": "proposal",     "proposal_id": "...", "summary": "...", "evidence": {...}, "requires_confirmation": true}
{"type": "coverage",     "blocking": {...}, "non_blocking": {...}}
{"type": "saved",        "at": "..."}
{"type": "error",        "code": "...", "message": "...", "client_ref": "..."}
```

**Design notes**
- `client_ref` echoes back in `ack` — this is what lets the frontend show a line as settling immediately and settle it on confirmation.
- **`ack` is sent before any LLM work begins.** Non-negotiable; it is what makes the interface feel responsive.
- All server→client messages carrying state changes include `seq` so the client can detect gaps.
- One connection per session. A second connection for the same session is rejected with a clear code.
- Heartbeat with configurable interval; clean teardown of the autosave task on disconnect.
- `POST /finish` returns immediately; the card build runs as a background task and its status is polled via `GET /card`.

`api/dev/harness.html` — a single static page: connects the socket, shows the raw message stream, sends messages and edits. Dev only, not shipped, but it will save you hours.

**Test cases**

*REST*
1. `test_create_session_returns_id_and_document`
2. `test_create_session_twice_for_same_category_conflicts` — 409.
3. `test_get_document_matches_renderer_output`
4. `test_save_persists_and_returns_timestamp`
5. `test_finish_returns_immediately` — assert the response arrives without waiting for the card build, using a deliberately slow fake sink.
6. `test_finish_marks_status_complete`
7. `test_finish_blocked_when_blocking_coverage_incomplete` — 422 with the open items listed.
8. `test_card_status_transitions_pending_to_ready`
9. `test_card_build_failure_does_not_revert_session_status` — session stays complete; card status reports failure.
10. `test_unknown_session_returns_404`

*WebSocket*
11. `test_ack_sent_before_llm_called` — the fake LLM blocks; assert the ack has already been delivered.
12. `test_message_produces_block_update_and_chat`
13. `test_edit_produces_block_update_without_llm`
14. `test_sequence_numbers_strictly_increase_across_mixed_message_and_edit_traffic`
15. `test_proposal_then_confirm_commits`
16. `test_proposal_then_reject_leaves_state_unchanged`
17. `test_second_connection_for_same_session_rejected`
18. `test_error_message_includes_client_ref`
19. `test_disconnect_cancels_autosave_task`
20. `test_reconnect_after_disconnect_receives_current_document`
21. `test_malformed_client_message_returns_error_not_crash`

*End to end*
22. `test_full_session_happy_path` — create → read document → answer three questions → one direct edit → one lookup → one override with evidence → save → finish → card written. Assert: card contains all confirmed meanings, uncertainty markers survived, and the change log fully explains the final state.

---

### Phase 9 — Card builder and S3

**Goal.** Emit the model card into the static template shape; add the real storage adapter.

**Deliverables**
- `core/card_builder.py` — `SessionState → CardDocument` matching `fixtures/model_card.template.json`:
  - meanings inline
  - bulky artifacts as `references` entries with opaque pointers
  - uncertainty carried through: every note that ended `unsure`, `open` or `set_aside` appears marked
  - identity block with category and version number
- `adapters/card_fixture.py` — writes to local storage in dev/test
- `adapters/storage_s3.py` — boto3, with versioning assumed on the bucket; tested with `moto`
- Version assignment: **one per finished session**, incrementing from the highest existing version for that category

**Test cases**
1. `test_card_contains_every_confirmed_meaning`
2. `test_card_marks_unsure_and_open_items`
3. `test_card_contains_no_bulk_data` — assert the serialised card is under a size ceiling and contains no row arrays.
4. `test_card_references_have_required_shape` — every reference has `ref_id`, `kind`, `pointer`.
5. `test_card_version_increments_from_existing` — v1 exists → new session yields v2.
6. `test_card_first_version_is_v1`
7. `test_card_is_deterministic_for_same_state`
8. `test_card_build_is_idempotent` — building twice for the same finished session does not create v2.
9. `test_s3_adapter_writes_and_reads` — moto.
10. `test_s3_adapter_retries_transient_error`
11. `test_storage_port_contract` — one parametrised suite run against **both** the local and S3 adapters, asserting identical behaviour. This is the test that keeps the abstraction honest.

---

### Phase 10 — Hardening

**Goal.** Production-ready edges.

**Deliverables**
- Rate limiting on the WS channel per session
- Payload size limits on all inbound messages
- Graceful shutdown: finish in-flight commits, force a save, close sockets cleanly
- `GET /health` extended with dependency checks; `GET /ready` separately
- OpenAPI documentation complete, with examples on every endpoint
- `README.md` covering: architecture, running locally, the WS protocol, how to swap the fixtures for real upstream artifacts, and the settings reference
- An architecture decision record per non-negotiable rule in `docs/adr/`

**Test cases**
1. `test_oversized_message_rejected_with_error`
2. `test_rate_limit_triggers_after_threshold`
3. `test_shutdown_forces_save_of_dirty_session`
4. `test_shutdown_completes_inflight_commit`
5. `test_ready_returns_false_when_storage_unavailable`
6. `test_openapi_schema_generates_without_error`

---

## 5. Cross-cutting test requirements

Beyond per-phase tests, these must exist by the end:

- **Architecture tests** — no `litellm` import outside its adapter; no `fastapi` import in `domain/` or `core/`; no `adapters` import in `domain/`. Walk the AST and assert.
- **Determinism tests** — renderer, question ordering and card builder each produce identical output for identical input, ten runs.
- **Property test** — commit-log fold equals applied state, over randomised change sequences.
- **Contract test** — the `StoragePort` suite run against every adapter.
- **A test that the LLM cannot write** — construct a turn where the LLM returns a change touching an anchor the manager never mentioned, and assert it is rejected by scoping rather than committed.

That last one is the single most important test in the suite. Write it early, keep it passing.

---

## 6. Working agreement

- One phase per branch. Conventional commits (`feat:`, `test:`, `refactor:`, `chore:`).
- Do not begin a phase until the previous one's gate is green.
- At the end of each phase, output: what was built, what the tests cover, anything you had to decide that this brief did not specify, and anything in this brief that turned out to be wrong or impractical. **Say so plainly rather than working around it silently.**
- If a requirement here conflicts with a non-negotiable rule in section 0, the rule wins — and flag the conflict.

---

## 7. Out of scope

Do not build any of this:

- The React frontend (beyond the dev harness)
- The extraction step or the relationship-graph step
- The answering agent
- The real model card schema — the template is a placeholder
- Authentication and authorisation — assume an upstream trusted identity, take the category and actor from headers, and leave a clearly marked seam
- Multi-user editing, session resume, concurrent windows
- Any DynamoDB implementation — pointers in the card are opaque strings for now
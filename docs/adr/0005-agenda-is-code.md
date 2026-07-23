# 5. Which question comes next is decided by code

**Status.** Accepted, and enforced by tests.

## Context

The session is an hour. What gets asked in it determines what the card knows. A model
choosing the order would make that unrepeatable and unarguable — you could not ask why
a question came third.

## Decision

`core/coverage_policy.py` decides. Priority is an explicit scoring function —
`BASE_SCORES[kind] + 10 × dependents` — so a table's meaning outranks any single link
that touches it. Ordering breaks ties on blocking, then priority, then anchor, then id.
The model interprets answers and phrases questions; it never picks one.

## Consequences

`next_question` is deterministic: the same state always yields the same question.
Changing what gets asked first means changing a weight in one place, and the change can
be argued with. `advance` costs no model call.

## How it is held

`test_next_question_is_deterministic` — ten runs, one answer.
`test_advance_returns_next_question_from_policy` asserts the model was never called.
`test_higher_dependency_question_ranks_first`.

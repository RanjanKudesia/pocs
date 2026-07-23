# 4. A change may only touch the lines it names

**Status.** Accepted, and enforced by the most important test in the suite.

## Context

A manager describing one table should not find a neighbouring table quietly rewritten,
whether by a model being helpful or by a future bug in how changes are applied.

## Decision

Every `Change` declares `anchors`. The commit engine checks scope **twice**:

1. Before applying — the declared anchors against the deltas' anchors.
2. After applying — by diffing the two states directly, notes and agenda alike.

Either check failing raises `UnscopedChangeError` and leaves state untouched.

## Consequences

The second check is defence in depth: the first trusts the change's own account of
itself, the second trusts nothing. It is what makes the rule hold against a cascading
bug in `apply_change`, not only against a badly-behaved model.

## How it is held

`test_the_llm_cannot_write_outside_what_the_manager_named` — the brief calls this the
single most important test in the suite.
`test_commit_refuses_a_change_that_reached_further_than_its_deltas` monkeypatches
`apply_change` into a version that cascades, and asserts the commit is refused.
`test_a_change_cannot_settle_a_question_on_a_line_it_did_not_name` extends it to the
agenda.

# 6. State is a fold of an append-only log

**Status.** Accepted, and enforced by a property test.

## Context

The card is read months later by people who were not in the room. "What was agreed" is
not enough; "why, and against what" matters, particularly where the manager overruled
what the figures said.

## Decision

`ChangeLog` is append-only. `SessionState` is the fold of it. Undo appends an inverse
entry; nothing is ever removed. Saved documents store the *starting* state and the log
rather than the current state, and loading folds it back.

## Consequences

A stored document cannot disagree with its own history. An override records the claim,
the reason and the contradicting evidence side by side.

Undoing a removal puts the line back at the end of the note list rather than where it
sat, because nothing records its position. The renderer groups by sheet and table, so
the document the manager reads is unaffected — a real limitation, deliberately not
fixed with speculative machinery.

## How it is held

`test_fold_equals_applied_state_over_random_change_sequences` — hypothesis, seventy-five
generated scripts of rewrites, confirmations, removals and additions.
`test_undo_appends_inverse_not_deletion`.
`test_commit_records_evidence_on_override`.

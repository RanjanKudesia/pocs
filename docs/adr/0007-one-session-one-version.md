# 7. One session, one version; sessions are never resumed

**Status.** Accepted, and enforced by tests.

## Context

A category manager's understanding is a considered position taken at a point in time.
Half of one, picked up a fortnight later, is neither the old position nor a new one.

## Decision

`SessionRegistry` allows one open session per category and raises
`SessionAlreadyActiveError` on a second. Saving during a session updates that session's
document in place. Only finishing mints a card version, incrementing from the highest
already stored. Finishing twice returns the same version.

## Consequences

Version numbers mean something: each is one sitting with one person. Autosave protects
against a crash losing the last two minutes, not against abandoning a session and
returning to it.

The registry is in-memory, so a process restart frees every category and orphans the
autosaved document. That is consistent with never resuming, but it means the guarantee
is per-process rather than durable — worth knowing before running more than one
instance.

## How it is held

`test_registry_rejects_second_session_for_same_category`.
`test_card_version_increments_from_existing` and `test_card_build_is_idempotent`.

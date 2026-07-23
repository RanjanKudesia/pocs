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

**Amended.** A session may now be *resumed* — `POST /sessions/{id}/resume` reads the
saved document back, folds its log into state and puts it on the air with its
conversation intact. This does not weaken the rule: it is still one session, still one
version, and the one-per-category check still applies to a resumed session. What it
removes is the accident of losing an hour's work to a deploy or a dropped laptop.

Starting a *second* session for a category remains an error. Resuming is picking the
same sitting back up, not starting another.

## Consequences

Version numbers mean something: each is one sitting with one person. Autosave protects
against a crash losing the last two minutes, not against abandoning a session and
returning to it.

The registry is in-memory, so a process restart frees every category. The document is no
longer orphaned — it can be resumed — but the one-per-category guarantee is still
per-process. Two instances behind a load balancer could each open the same category.
That needs a shared lock before this runs anywhere but on one node.

## How it is held

`test_registry_rejects_second_session_for_same_category`.
`test_card_version_increments_from_existing` and `test_card_build_is_idempotent`.

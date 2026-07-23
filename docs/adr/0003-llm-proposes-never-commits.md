# 3. The model proposes; the commit engine decides

**Status.** Accepted, and enforced by tests.

## Context

A model asked to interpret a sentence will sometimes interpret it generously. If it
could write, a generous interpretation would become the record.

## Decision

`agent/nodes/interpret.py` returns a `Change` with `seq is None` — a proposal. Every
anchor it names is checked against the anchors that actually exist; one that does not
becomes a request for clarification, never a guess. Committing happens outside the
graph, through the commit engine.

`LLMResult.parsed` is already the caller's own Pydantic model, so no raw model output
reaches anything downstream.

## Consequences

A model failure produces a clarifying question or a readable error, not a corrupted
document. The blast radius of a bad interpretation is one proposal.

## How it is held

`test_interpret_produces_change_naming_expected_anchor` asserts `seq is None`.
`test_interpret_unknown_anchor_asks_for_clarification` asserts no proposal at all.

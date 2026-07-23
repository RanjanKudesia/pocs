# 1. All state moves through one commit path

**Status.** Accepted, and enforced by tests.

## Context

State changes arrive from three directions: the manager typing into the chat, the
manager editing a line directly, and the system seeding the agenda at the start. Left
alone, each would grow its own way of writing, and no one place would know the order
things happened in.

## Decision

Every mutation becomes a `Change` and passes through `CommitEngine`. The engine assigns
a strictly increasing sequence number, appends to the log, and applies the change.
Nothing else writes to `SessionState`.

`WorkingCopy.record` is the only method that mutates held state, and only the commit
engine calls it.

## Consequences

Sequence numbers are dense and total, so a client can detect a gap. Every change has an
actor, an origin and a timestamp. The agenda moves through the same path as the notes,
which is why `Change` carries `question_deltas` as well as `deltas`.

The cost is ceremony: settling a question means building a delta rather than setting a
field. That is the point.

## How it is held

`test_commit_assigns_monotonic_sequence` — a hundred commits, no gaps.
`test_sequence_numbers_strictly_increase_across_mixed_traffic` — edits and messages
interleaved over the socket.

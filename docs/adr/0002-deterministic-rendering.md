# 2. The notes are generated from state, never written by a model

**Status.** Accepted, and enforced by tests.

## Context

The manager reads the left-hand pane and takes it as the record of what was agreed. If
a model wrote any part of it, that record would drift — the same state could read
differently on two afternoons, and nobody could say which reading was the agreed one.

## Decision

`core/renderer.py` is a pure function from `SessionState` to a list of blocks. There is
no model in the path. The output is structure — headings and addressable note blocks —
not an HTML string; the frontend decides how it looks.

## Consequences

The same state renders byte-identically every time, so a diff between two renderings is
always a real change. Rendering can be done on any node without coordination. A model
that hallucinates affects one note's *text*, which passed through the commit engine and
is attributed — not the document's shape.

The renderer holds the business vocabulary, which means adding a note kind means adding
a label there rather than teaching a prompt.

## How it is held

`test_render_is_deterministic_across_ten_runs`, a committed golden snapshot, and
`test_render_contains_no_technical_vocabulary` — a word-boundary check over every
visible string for `grain`, `foreign key`, `cardinality`, `schema`, `join` and
`primary key`.

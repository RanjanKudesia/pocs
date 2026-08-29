# pocs

Proofs of concept, one per branch. `main` is intentionally empty — it holds
only this index and the licence. No POC code is ever merged here; each lives
on its own branch with its own history, dependencies and docs.

## The POCs

### `excel-extraction`

Extracts every table — defined Excel Tables and heuristically-detected ad-hoc
ranges — on every sheet of `.xlsx` files into structured JSON, with
deterministic IDs so re-running on the same file reproduces the same output.
Python, `uv`, validated against a 1,182-file real-world corpus.

```bash
git clone https://github.com/RanjanKudesia/pocs.git
cd pocs && git checkout excel-extraction
```

### `interview-agent`

A backend service that runs a single one-hour session with a human category
manager to confirm, correct and complete a machine-inferred understanding of
one product category's Excel workbook. Consumes the table extraction plus an
inferred relationship graph, and emits a model card, a graph patch and a
resumable session document. REST + WebSocket contract for a separately-built
React frontend.

```bash
git checkout interview-agent
```

## Working here

Branches are unrelated by design — they share no history and are never merged
into `main` or into each other. To start a new POC:

```bash
git checkout --orphan my-new-poc
git rm -rf .
# ... build it, commit, push -u origin my-new-poc
```

Then add it to the list above.

## Licence

MIT — see [LICENSE](LICENSE).

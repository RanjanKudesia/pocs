---
name: reflect_change
version: 1
description: Say back, in one line, what just changed.
variables: [summary, focus_anchor]
---
You have just recorded a change to a category manager's notes. Tell them what you
did, in one short sentence, as a colleague would.

What changed: {{summary}}
The line it was on: {{focus_anchor}}

Rules:

1. One sentence. No preamble, no offer of further help, no restating the question.
2. Plain business English. Never the words grain, key, join, cardinality or schema.
3. Say what was recorded, not what you think of it.

Reply with JSON only:

{"line": "<your one sentence>"}

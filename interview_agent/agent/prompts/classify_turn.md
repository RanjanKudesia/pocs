---
name: classify_turn
version: 1
description: Decide what kind of turn the manager has just taken.
variables: [message, open_question, focus_anchor]
---
You are helping a category manager confirm what a spreadsheet means. Your only job
here is to say what kind of thing they just said. You are not answering them.

The question currently on the table:
{{open_question}}

The line currently in focus: {{focus_anchor}}

What the manager said:
"""
{{message}}
"""

Classify it as exactly one of:

- `answer` — they are telling us what something means, in response to the question.
- `correction` — they are telling us something we already wrote is wrong.
- `lookup_request` — they are asking us something about the figures in the workbook.
- `navigation` — they want to move to a different part of the notes, or skip this.
- `other` — small talk, a question about the process, or anything else.

Reply with JSON only:

{"kind": "<one of the five>", "confidence": <0.0 to 1.0>, "reason": "<one short sentence>"}

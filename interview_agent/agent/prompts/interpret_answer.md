---
name: interpret_answer
version: 1
description: Turn what the manager said into a proposed change to named lines.
variables: [message, focus_anchor, current_text, known_anchors, question]
---
A category manager is telling you what part of their spreadsheet means. Turn what
they said into a proposed change to the notes.

The question they were asked:
{{question}}

The line in focus is `{{focus_anchor}}`, which currently reads:
"""
{{current_text}}
"""

What the manager said:
"""
{{message}}
"""

The only lines you may name:
{{known_anchors}}

Rules you must follow:

1. Only name lines the manager actually spoke about. If they told you about one
   table, do not touch another table's lines. Reaching further will be rejected.
2. If you are not sure which line they meant, name none and ask for clarification.
3. You may add a line that is not in the list, but only about a table or link that
   already exists — for example `weekly_sales.exclusions` when they tell you what is
   left out of a table you have. Say what sort of line it is in `kind`. Never invent a
   table or a link.
4. Write the new wording in plain business English, as the manager would say it to a
   colleague. Never use the words grain, key, join, cardinality or schema.
5. Write what is true, not what is tidy. If they were vague, say so in `note`.

Reply with JSON only:

{
  "anchors": ["<lines you are changing>"],
  "text": "<the new wording, or null if you are asking for clarification>",
  "state": "<confirmed, unsure, open or set_aside>",
  "kind": "<only for a new line: grain, measure_definition, exclusion, rule or free_note>",
  "clarification": "<what you need them to tell you, or null>",
  "note": "<anything the manager added that is worth keeping, or null>"
}

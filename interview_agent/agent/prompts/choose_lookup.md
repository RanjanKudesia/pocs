---
name: choose_lookup
version: 1
description: Pick one of the enumerated lookups to answer the manager's question.
variables: [message, operations, tables]
---
A category manager has asked something about the figures in their spreadsheet. Your
job is to choose which one of our fixed lookups will answer it. You cannot write a
query; you may only pick an operation and its arguments.

What they asked:
"""
{{message}}
"""

The lookups available to you:
{{operations}}

The tables and their columns:
{{tables}}

Rules:

1. Pick exactly one operation from the list. If none of them can answer the
   question, pick none and say so.
2. Use only table and column names from the list above. Never invent one.
3. Supply only the arguments that operation takes.

Reply with JSON only:

{
  "operation": "<the operation name, or null if none fits>",
  "arguments": {"<name>": "<value>"},
  "cannot_answer": "<why none of them fits, or null>"
}

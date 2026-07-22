"""Prints the notes for the fixture category, so a human can read what we render.

Run with ``uv run python -m interview_agent.dev.render_preview``.
"""

from __future__ import annotations

import sys
from typing import TextIO

from interview_agent.adapters.graph_fixture import FixtureGraphSource
from interview_agent.core.graph_mapping import build_initial_state
from interview_agent.core.renderer import HeadingBlock, NoteBlock, RenderedDocument, render
from interview_agent.settings import get_settings

INDENT = "  "


def as_text(document: RenderedDocument) -> str:
    """Flatten the document into something readable in a terminal."""
    lines: list[str] = [document.title, "=" * len(document.title), ""]

    for block in document.blocks:
        if isinstance(block, HeadingBlock):
            lines.extend(["", f"{'#' * block.level} {block.text}", ""])
            continue
        lines.extend(_note_lines(block))

    return "\n".join(lines) + "\n"


def _note_lines(block: NoteBlock) -> list[str]:
    lines = [f"{INDENT}{block.label}: {block.text}", f"{INDENT}{INDENT}[{block.state}]"]
    lines.extend(f"{INDENT}{INDENT}{detail}" for detail in block.detail)
    lines.append(f"{INDENT}{INDENT}<{block.anchor}>")
    lines.append("")
    return lines


def main(category_id: str = "beverages", out: TextIO | None = None) -> None:
    """Render the fixture category's notes to ``out`` (stdout by default)."""
    settings = get_settings()
    source = FixtureGraphSource(settings.json2_path)

    state = build_initial_state(category_id, source.load(category_id))

    (out or sys.stdout).write(as_text(render(state)))


if __name__ == "__main__":  # pragma: no cover — exercised via main()
    main()

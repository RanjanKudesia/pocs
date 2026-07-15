"""Render extracted tables as human-readable Markdown -- one table after
another for a given file, each with its metadata, for spot-checking output
without opening the JSON (see README "Markdown output")."""

from __future__ import annotations

from typing import Any

from .models import TableRecord

DEFAULT_MAX_ROWS = 500
DEFAULT_MAX_CELL_CHARS = 500
"""Cap on characters rendered per cell. Markdown output is a human preview,
not the machine format (that's JSONL, which is never truncated) -- and real
files exist where a single cell holds over a megabyte of text (e.g. Apache
POI's shared-strings stress files), which without this cap turned one
file's markdown into 1.5 GB."""


def _truncate(text: str, max_chars: int) -> str:
    """Cap text at max_chars with an explicit marker; max_chars <= 0 means unlimited."""
    if max_chars > 0 and len(text) > max_chars:
        return f"{text[:max_chars]}... (+{len(text) - max_chars:,} more chars)"
    return text


def _escape_cell(value: Any, max_chars: int = DEFAULT_MAX_CELL_CHARS) -> str:
    """Make a value safe to embed in a GFM table cell: escape backslashes and
    pipes (both are meaningful to a markdown table), flatten embedded
    newlines (raw newlines break a table row), and truncate very long text
    (see DEFAULT_MAX_CELL_CHARS). max_chars <= 0 means unlimited."""
    if value is None:
        return ""
    text = _truncate(str(value), max_chars)
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    text = text.replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")
    return text


def _render_data_table(headers: list[str], data: list[dict[str, Any]], max_rows: int, max_cell_chars: int) -> str:
    if not headers:
        return "_(no columns)_"

    header_line = "| " + " | ".join(_escape_cell(h, max_cell_chars) for h in headers) + " |"
    separator_line = "| " + " | ".join("---" for _ in headers) + " |"

    total = len(data)
    limited = data if max_rows <= 0 else data[:max_rows]
    row_lines = [
        "| " + " | ".join(_escape_cell(row.get(h), max_cell_chars) for h in headers) + " |" for row in limited
    ]

    lines = [header_line, separator_line, *row_lines]
    if max_rows > 0 and total > max_rows:
        lines.append("")
        lines.append(f"_... showing {max_rows} of {total} rows ..._")
    return "\n".join(lines)


def render_table_markdown(
    record: TableRecord,
    index: int,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_cell_chars: int = DEFAULT_MAX_CELL_CHARS,
) -> str:
    """Render one table: a metadata bullet list followed by its data table."""
    if record.table_name:
        source_line = f"{record.source.value} (table name: `{record.table_name}`)"
    else:
        source_line = record.source.value

    # Header names go through the same truncation as data cells -- a header
    # synthesized from a huge cell would otherwise blow up the metadata lines.
    dtypes_line = (
        ", ".join(f"`{_truncate(col, max_cell_chars)}`: {dtype}" for col, dtype in record.dtypes.items())
        or "(none)"
    )
    warnings_line = "; ".join(record.warnings) if record.warnings else "none"
    # Backtick-wrap each header so a comma *inside* a header name can't be
    # confused with the separator between names.
    headers_line = (
        ", ".join(f"`{_truncate(h, max_cell_chars)}`" for h in record.headers) if record.headers else "(none)"
    )

    metadata = "\n".join(
        [
            f"- **ID:** `{record.id}`",
            f"- **Source:** {source_line}",
            f"- **Sheet:** {record.sheet}",
            f"- **Range:** {record.range}",
            f"- **Rows x Cols:** {record.n_rows} x {record.n_cols}",
            f"- **Headers:** {headers_line}",
            f"- **Dtypes:** {dtypes_line}",
            f"- **Warnings:** {warnings_line}",
        ]
    )

    data_table = _render_data_table(record.headers, record.data, max_rows, max_cell_chars)

    return f"## Table {index} — {record.sheet}!{record.range}\n\n{metadata}\n\n{data_table}"


def render_file_markdown(
    records: list[TableRecord],
    file_label: str,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_cell_chars: int = DEFAULT_MAX_CELL_CHARS,
) -> str:
    """Render every table detected in one file as a single Markdown document,
    tables in the order they were found, one after another."""
    if not records:
        return f"# {file_label}\n\nNo tables detected.\n"

    sections = [render_table_markdown(r, i, max_rows, max_cell_chars) for i, r in enumerate(records, start=1)]
    body = "\n\n---\n\n".join(sections)
    return f"# {file_label}\n\n**{len(records)} table(s) found**\n\n---\n\n{body}\n"

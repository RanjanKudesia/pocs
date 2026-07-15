"""Merged-cell handling.

Policy (see ExtractionConfig.merge_policy / README "Merged cell policy"):
- FFILL (default): every cell covered by a merged range -- in the header row
  or the data body -- takes the merge's top-left value. openpyxl already
  returns None for the non-anchor cells of a merge, so this is the only
  place that value actually comes from.
- BLANK: leave non-anchor cells as None (raw openpyxl behavior).
"""

from __future__ import annotations

from typing import Any

from openpyxl.worksheet.worksheet import Worksheet

from .models import MergePolicy


def build_merge_value_map(ws: Worksheet) -> dict[tuple[int, int], Any]:
    """Map every (row, col) inside any merged range to that merge's anchor value.

    Merge extents are clamped to the sheet's used range: a merge spanning a
    whole column (~1M rows) would otherwise expand into ~1M dict entries,
    and cells beyond the used range are never read during extraction anyway.
    """
    mapping: dict[tuple[int, int], Any] = {}
    used_max_row = ws.max_row or 1
    used_max_col = ws.max_column or 1
    for merged_range in ws.merged_cells.ranges:
        anchor_value = ws.cell(merged_range.min_row, merged_range.min_col).value
        max_row = min(merged_range.max_row, used_max_row)
        max_col = min(merged_range.max_col, used_max_col)
        for row in range(merged_range.min_row, max_row + 1):
            for col in range(merged_range.min_col, max_col + 1):
                mapping[(row, col)] = anchor_value
    return mapping


def resolve_cell_value(
    row: int,
    col: int,
    raw_value: Any,
    merge_map: dict[tuple[int, int], Any],
    policy: MergePolicy,
) -> Any:
    if policy is MergePolicy.FFILL and (row, col) in merge_map:
        return merge_map[(row, col)]
    return raw_value

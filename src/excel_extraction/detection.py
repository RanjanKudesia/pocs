"""Table region detection.

Two passes per sheet:
1. `defined_table_regions` -- read `ws.tables` (openpyxl), authoritative.
2. `heuristic_table_regions` -- connected-component labeling over a boolean
   "cell has a value" occupancy matrix, restricted to the area *not* already
   covered by a defined Table.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
from openpyxl.utils import get_column_letter, range_boundaries
from openpyxl.worksheet.worksheet import Worksheet
from python_calamine import CalamineSheet
from scipy import ndimage

from .models import ExtractionConfig, TableSource

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TableRegion:
    """A detected table's bounding box, in openpyxl's 1-indexed, inclusive convention."""

    source: TableSource
    min_row: int
    max_row: int
    min_col: int
    max_col: int
    table_name: str | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)
    header_row_count: int = 1
    """From a defined Table's headerRowCount: 0 means the header row is hidden
    and every row in the range is data (use `column_names` for headers)."""
    column_names: tuple[str, ...] | None = None
    """A defined Table's declared column names (available even when the header
    row is hidden). None for heuristic regions."""

    @property
    def range_str(self) -> str:
        return (
            f"{get_column_letter(self.min_col)}{self.min_row}:"
            f"{get_column_letter(self.max_col)}{self.max_row}"
        )

    @property
    def n_rows(self) -> int:
        return self.max_row - self.min_row + 1

    @property
    def n_cols(self) -> int:
        return self.max_col - self.min_col + 1


def defined_table_regions(ws: Worksheet) -> list[TableRegion]:
    """Authoritative regions from `Insert -> Table` (openpyxl `ws.tables`)."""
    regions = []
    for tbl in ws.tables.values():
        min_col, min_row, max_col, max_row = range_boundaries(tbl.ref)
        try:
            column_names: tuple[str, ...] | None = tuple(tbl.column_names) or None
        except Exception:  # malformed tableColumns XML -- fall back to first-row headers
            column_names = None
        header_row_count = tbl.headerRowCount if tbl.headerRowCount is not None else 1
        regions.append(
            TableRegion(
                source=TableSource.DEFINED_TABLE,
                min_row=min_row,
                max_row=max_row,
                min_col=min_col,
                max_col=max_col,
                table_name=tbl.name,
                header_row_count=header_row_count,
                column_names=column_names,
            )
        )
    return regions


def build_occupancy_matrix(calamine_sheet: CalamineSheet) -> tuple[np.ndarray, int, int]:
    """Boolean occupancy matrix for the sheet, 0-indexed, cropped to the
    sheet's actual used range (not anchored at A1).

    Returns (matrix, row_offset, col_offset): matrix[0, 0] corresponds to
    real sheet cell (row_offset, col_offset) in 0-indexed terms. Cropping
    (rather than always allocating from A1) matters for sheets whose only
    content sits far from A1 -- a table anchored at, say, row 500,000 would
    otherwise force a 500,000-row boolean matrix even though the populated
    area is tiny.

    A cell counts as occupied if it holds a value that isn't `None` or the
    empty string.
    """
    # NB: deliberately not using total_height/total_width here -- empirically
    # they report the 0-indexed `end` coordinate rather than a true row/col
    # count (i.e. off by one from what their names suggest), which reads as
    # 0 for any sheet whose data occupies exactly one row. `start` is the
    # documented way to detect "no data at all" (it's None in that case).
    if calamine_sheet.start is None:
        return np.zeros((0, 0), dtype=bool), 0, 0

    grid = calamine_sheet.to_python(skip_empty_area=True)
    if not grid:
        return np.zeros((0, 0), dtype=bool), 0, 0
    row_offset, col_offset = calamine_sheet.start

    width = max(len(row) for row in grid)
    # Rows returned by calamine can be ragged (trailing blank cells dropped);
    # pad short rows with a value that reads as "unoccupied" below.
    occupancy = np.zeros((len(grid), width), dtype=bool)
    for i, row in enumerate(grid):
        for j, value in enumerate(row):
            if value is not None and value != "":
                occupancy[i, j] = True
    return occupancy, row_offset, col_offset


def apply_merge_occupancy(occupancy: np.ndarray, ws: Worksheet, row_offset: int = 0, col_offset: int = 0) -> np.ndarray:
    """Mark every cell of a merged range as occupied if the merge's anchor
    (top-left) cell has a value.

    Calamine and openpyxl both report `None` for the non-anchor cells of a
    merge, so without this step a merged header spanning multiple columns
    (with nothing separately populated underneath the extra columns) reads
    as a blank column/row gap and fractures one table into two. This applies
    regardless of MergePolicy, which only governs the *value* written into
    non-anchor cells during extraction, not detection topology.

    `row_offset`/`col_offset` translate from `ws`'s absolute 1-indexed
    coordinates into `occupancy`'s local coordinates, for when `occupancy`
    has been cropped to a used-range smaller than the full sheet.
    """
    if occupancy.size == 0:
        return occupancy
    updated = occupancy.copy()
    max_r, max_c = updated.shape
    for merged_range in ws.merged_cells.ranges:
        anchor = ws.cell(merged_range.min_row, merged_range.min_col).value
        if anchor is None or anchor == "":
            continue
        r0, c0 = merged_range.min_row - 1 - row_offset, merged_range.min_col - 1 - col_offset
        r1 = merged_range.max_row - 1 - row_offset
        c1 = merged_range.max_col - 1 - col_offset
        r0, c0 = max(r0, 0), max(c0, 0)
        r1, c1 = min(r1, max_r - 1), min(c1, max_c - 1)
        if 0 <= r0 <= r1 < max_r and 0 <= c0 <= c1 < max_c:
            updated[r0 : r1 + 1, c0 : c1 + 1] = True
    return updated


def _mask_covered_regions(
    occupancy: np.ndarray, covered: list[TableRegion], row_offset: int = 0, col_offset: int = 0
) -> np.ndarray:
    """Zero out cells already claimed by a defined Table.

    `covered` regions are in `ws`'s absolute 1-indexed coordinates;
    `row_offset`/`col_offset` translate them into `occupancy`'s local
    (possibly cropped) coordinates.
    """
    masked = occupancy.copy()
    max_r, max_c = masked.shape
    for r in covered:
        r0 = max(r.min_row - 1 - row_offset, 0)
        c0 = max(r.min_col - 1 - col_offset, 0)
        r1 = min(r.max_row - row_offset, max_r)
        c1 = min(r.max_col - col_offset, max_c)
        if r0 < r1 and c0 < c1:
            masked[r0:r1, c0:c1] = False
    return masked


def _dilated(occupancy: np.ndarray) -> np.ndarray:
    """Bridge a single blank row/column inside an island (4-connectivity dilation)."""
    structure = ndimage.generate_binary_structure(2, 1)
    return ndimage.binary_dilation(occupancy, structure=structure, iterations=1)


def _trim_blank_borders(occupancy: np.ndarray, r0: int, r1: int, c0: int, c1: int) -> tuple[int, int, int, int] | None:
    """Shrink a bbox to drop fully-blank leading/trailing rows/cols (0-indexed, inclusive)."""
    sub = occupancy[r0 : r1 + 1, c0 : c1 + 1]
    row_has = sub.any(axis=1)
    col_has = sub.any(axis=0)
    if not row_has.any():
        return None
    rows_idx = np.flatnonzero(row_has)
    cols_idx = np.flatnonzero(col_has)
    return (
        r0 + int(rows_idx[0]),
        r0 + int(rows_idx[-1]),
        c0 + int(cols_idx[0]),
        c0 + int(cols_idx[-1]),
    )


def _split_on_gaps(
    occupancy: np.ndarray, r0: int, r1: int, c0: int, c1: int, axis: int
) -> list[tuple[int, int, int, int]]:
    """Split a bbox wherever the *true* (non-dilated) occupancy has a fully
    blank row (axis=0) or column (axis=1) running across it."""
    sub = occupancy[r0 : r1 + 1, c0 : c1 + 1]
    has_content = sub.any(axis=1 - axis)
    regions = []
    start = None
    for i, has in enumerate(has_content):
        if has and start is None:
            start = i
        elif not has and start is not None:
            regions.append((start, i - 1))
            start = None
    if start is not None:
        regions.append((start, len(has_content) - 1))

    if axis == 0:
        return [(r0 + s, r0 + e, c0, c1) for s, e in regions]
    return [(r0, r1, c0 + s, c0 + e) for s, e in regions]


def _split_on_internal_blank_rows_and_cols(
    occupancy: np.ndarray, r0: int, r1: int, c0: int, c1: int
) -> list[tuple[int, int, int, int]]:
    """Split a (possibly dilation-merged) bbox back into sub-regions wherever the
    true occupancy has a fully blank row or column running across it -- this is
    how we avoid blindly merging two tables that a single-blank-row/col dilation
    pass bridged together (see edge cases: two tables separated by exactly one
    blank row, or two tables side by side separated by one blank column).

    Runs to a fixpoint: a column split can expose a row gap that wasn't
    full-width before (and vice versa) -- e.g. two stacked tables in columns
    A-C beside one tall table in columns E-G, where the blank row between the
    stacked pair doesn't span the tall neighbor. A single row-then-col pass
    would leave the stacked pair merged.
    """
    final: list[tuple[int, int, int, int]] = []
    pending: list[tuple[int, int, int, int]] = [(r0, r1, c0, c1)]
    while pending:
        bbox = pending.pop()
        trimmed = _trim_blank_borders(occupancy, *bbox)
        if trimmed is None:
            continue
        row_parts = _split_on_gaps(occupancy, *trimmed, axis=0)
        if len(row_parts) > 1:
            pending.extend(row_parts)
            continue
        col_parts = _split_on_gaps(occupancy, *trimmed, axis=1)
        if len(col_parts) > 1:
            pending.extend(col_parts)
            continue
        final.append(trimmed)
    final.sort()
    return final


def _is_trivial(bbox: tuple[int, int, int, int], config: ExtractionConfig) -> bool:
    r0, r1, c0, c1 = bbox
    n_rows = r1 - r0 + 1
    n_cols = c1 - c0 + 1
    if n_rows < config.min_rows or n_cols < config.min_cols:
        return True
    if n_rows == 1 and n_cols == 1:
        # A single populated cell is unambiguously a label, never a table --
        # this holds regardless of how min_rows/min_cols are tuned.
        return True
    return False


def heuristic_table_regions(
    occupancy: np.ndarray,
    covered: list[TableRegion],
    config: ExtractionConfig,
    row_offset: int = 0,
    col_offset: int = 0,
) -> list[TableRegion]:
    """Find ad-hoc table islands in the sheet area not already claimed by a
    defined Table, via 4-connected-component labeling of the occupancy matrix.

    `occupancy` may be cropped to a used range smaller than the full sheet;
    `row_offset`/`col_offset` (0-indexed) locate occupancy[0, 0] within the
    real sheet, and are added back onto every returned region's (1-indexed)
    bounds. `covered` is always in the real sheet's absolute coordinates.
    """
    if occupancy.size == 0:
        return []

    working = _mask_covered_regions(occupancy, covered, row_offset, col_offset)
    if not working.any():
        return []

    labeling_input = _dilated(working) if config.dilate_gaps else working
    structure = ndimage.generate_binary_structure(2, 1)
    labeled, _n_labels = ndimage.label(labeling_input, structure=structure)

    regions: list[TableRegion] = []
    for slices in ndimage.find_objects(labeled):
        if slices is None:
            continue
        r0, r1 = slices[0].start, slices[0].stop - 1
        c0, c1 = slices[1].start, slices[1].stop - 1

        # Dilation can bridge cells that aren't actually occupied; split back
        # on true blank rows/cols so we don't silently merge two distinct tables.
        for bbox in _split_on_internal_blank_rows_and_cols(working, r0, r1, c0, c1):
            if _is_trivial(bbox, config):
                continue
            rr0, rr1, cc0, cc1 = bbox
            regions.append(
                TableRegion(
                    source=TableSource.HEURISTIC,
                    min_row=rr0 + row_offset + 1,
                    max_row=rr1 + row_offset + 1,
                    min_col=cc0 + col_offset + 1,
                    max_col=cc1 + col_offset + 1,
                )
            )
    return regions

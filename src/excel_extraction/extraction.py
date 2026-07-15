"""Turn detected table regions into TableRecord JSON-ready objects, and the
top-level `extract_file` entrypoint that ties detection + extraction together
for a single workbook."""

from __future__ import annotations

import datetime
import io
import logging
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from python_calamine import CalamineWorkbook

from .detection import (
    TableRegion,
    apply_merge_occupancy,
    build_occupancy_matrix,
    defined_table_regions,
    heuristic_table_regions,
)
from .dtypes import infer_column_dtype
from .ids import generate_table_id
from .loader import load_workbook_bytes
from .merge_cells import build_merge_value_map, resolve_cell_value
from .models import CorruptFileError, ExtractionConfig, TableRecord, TableSource

logger = logging.getLogger(__name__)


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return value.total_seconds()
    return value


def _resolve_headers(header_row: tuple[Any, ...]) -> list[str]:
    names: list[str] = []
    seen: dict[str, int] = {}
    for idx, value in enumerate(header_row):
        name = str(value).strip() if value is not None and str(value).strip() else f"column_{idx + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name}_{seen[name]}"
        else:
            seen[name] = 1
        names.append(name)
    return names


def _string_density(row: tuple[Any, ...]) -> float:
    non_null = [v for v in row if v is not None and v != ""]
    if not non_null:
        return 0.0
    return sum(1 for v in non_null if isinstance(v, str)) / len(non_null)


def _detect_header_offset(rows: list[tuple[Any, ...]], config: ExtractionConfig) -> int:
    """0 (default) or 1: whether to treat rows[0] as a title row to drop
    rather than the header, based on string-density vs the next row."""
    if len(rows) < 2:
        return 0
    density0 = _string_density(rows[0])
    density1 = _string_density(rows[1])
    if density0 < config.header_density_threshold <= density1 and density1 > density0:
        return 1
    return 0


def _row_is_header_like(row: tuple[Any, ...], config: ExtractionConfig) -> bool:
    return _string_density(row) >= config.header_density_threshold


def _leading_banner_rows(ws: Worksheet, region: TableRegion) -> int:
    """Count leading rows of `region` that are single-row merged ranges
    spanning the region's full column width -- the classic "title banner
    merged across the top of a table" layout.

    The density-based title heuristic can't catch these: with the ffill
    merge policy the banner row reads as 100% string density (the merged
    value repeated into every column), which looks exactly like a header.
    The merge topology is the reliable signal, so check that directly.
    Requires the region to be at least 2 columns wide (a single-column
    "banner" is indistinguishable from a normal header cell) and to retain
    at least 2 rows after dropping banners.
    """
    if region.n_cols < 2:
        return 0
    full_width_banner_rows = {
        mr.min_row
        for mr in ws.merged_cells.ranges
        if mr.min_row == mr.max_row and mr.min_col <= region.min_col and mr.max_col >= region.max_col
    }
    offset = 0
    while region.min_row + offset in full_width_banner_rows and region.n_rows - offset > 2:
        offset += 1
    return offset


def _split_into_subtables(
    rows: list[tuple[Any, ...]], config: ExtractionConfig
) -> list[list[tuple[Any, ...]]]:
    """Split `rows` (a heuristic region's rows, after any leading-title-row
    drop) wherever a header-like row appears directly after a non-header-like
    row -- the signature of two tables glued together with zero blank
    row/column between them (so the row/column-gap splitting in detection.py
    has nothing to find). Only called when config.detect_internal_headers is
    on; see that flag's docstring for the false-positive tradeoff."""
    if len(rows) < 4:
        return [rows]
    for i in range(2, len(rows)):
        if _row_is_header_like(rows[i], config) and not _row_is_header_like(rows[i - 1], config):
            return [rows[:i], *_split_into_subtables(rows[i:], config)]
    return [rows]


def _extract_region_rows(
    ws: Worksheet,
    region: TableRegion,
    merge_map: dict[tuple[int, int], Any],
    config: ExtractionConfig,
) -> list[tuple[Any, ...]]:
    rows = []
    for row in ws.iter_rows(
        min_row=region.min_row, max_row=region.max_row, min_col=region.min_col, max_col=region.max_col
    ):
        rows.append(
            tuple(
                resolve_cell_value(cell.row, cell.column, cell.value, merge_map, config.merge_policy)
                for cell in row
            )
        )
    return rows


def _build_record_from_block(
    ws: Worksheet,
    region: TableRegion,
    file_label: str,
    config: ExtractionConfig,
    rows: list[tuple[Any, ...]],
    min_row: int,
    max_row: int,
    warnings: list[str],
) -> TableRecord | None:
    if not rows:
        return None

    if region.source is TableSource.DEFINED_TABLE and region.header_row_count == 0:
        # The Table's header row is hidden: every row in the range is data,
        # and the declared column names are the headers.
        declared = list(region.column_names or ())
        width = len(rows[0])
        declared = (declared + [None] * width)[:width]
        header_row: tuple[Any, ...] = tuple(declared)
        data_rows = rows
    else:
        header_row, *data_rows = rows

    # Defined Tables are authoritative -- never drop one as "too small".
    if region.source is not TableSource.DEFINED_TABLE and len(data_rows) < config.min_rows - 1:
        return None

    headers = _resolve_headers(header_row)
    # All rows (and hence headers/columns) share the region's width by
    # construction, so strict zips double as a cheap invariant check.
    columns = list(zip(*data_rows, strict=True)) if data_rows else [() for _ in headers]
    dtypes = {h: infer_column_dtype(col) for h, col in zip(headers, columns, strict=True)}
    data = [{h: _json_safe(v) for h, v in zip(headers, row, strict=True)} for row in data_rows]

    range_str = f"{get_column_letter(region.min_col)}{min_row}:{get_column_letter(region.max_col)}{max_row}"

    return TableRecord(
        id=generate_table_id(file_label, ws.title, range_str),
        file=file_label,
        sheet=ws.title,
        range=range_str,
        source=region.source,
        table_name=region.table_name,
        n_rows=len(data_rows),
        n_cols=len(headers),
        headers=headers,
        dtypes=dtypes,
        data=data,
        warnings=warnings,
    )


def build_table_records(
    ws: Worksheet,
    region: TableRegion,
    file_label: str,
    merge_map: dict[tuple[int, int], Any],
    config: ExtractionConfig,
) -> list[TableRecord]:
    """Build the TableRecord(s) for one detected region.

    Normally exactly one record. Can be more than one for a HEURISTIC region
    when config.detect_internal_headers finds a second header-like row glued
    directly under the first table's data with no blank row/column between
    them -- see that flag's docstring.
    """
    rows = _extract_region_rows(ws, region, merge_map, config)
    if not rows:
        return []

    warnings = list(region.warnings)
    header_offset = 0
    if region.source is TableSource.HEURISTIC:
        # Merged full-width banner rows first (topology-based, immune to the
        # ffill policy inflating their string density), then the density
        # heuristic for unmerged title rows.
        header_offset = _leading_banner_rows(ws, region)
        if header_offset == 0:
            header_offset = _detect_header_offset(rows, config)
        for dropped in rows[:header_offset]:
            title_text = ", ".join(dict.fromkeys(str(v) for v in dropped if v is not None and v != ""))
            warnings.append(f"dropped_leading_row_as_title: {title_text!r}")
    rows = rows[header_offset:]
    if not rows:
        return []

    if region.source is TableSource.HEURISTIC and config.detect_internal_headers:
        blocks = _split_into_subtables(rows, config)
    else:
        blocks = [rows]

    records: list[TableRecord] = []
    row_cursor = region.min_row + header_offset
    for i, block in enumerate(blocks):
        block_warnings = list(warnings) if i == 0 else ["split_from_internal_header_row"]
        record = _build_record_from_block(
            ws, region, file_label, config, block, row_cursor, row_cursor + len(block) - 1, block_warnings
        )
        if record is not None:
            records.append(record)
        row_cursor += len(block)
    return records


def _occupancy_from_openpyxl(ws: Worksheet) -> tuple[np.ndarray, int, int]:
    """Fallback occupancy builder used when calamine can't read a sheet.

    Cropped to the sheet's min/max used row/col (via a first pass over
    populated cells) rather than always allocating from A1, for the same
    reason build_occupancy_matrix crops: a sheet whose only content sits far
    from A1 shouldn't force an enormous mostly-empty matrix.
    """
    max_row, max_col = ws.max_row, ws.max_column
    if max_row is None or max_col is None or max_row == 0 or max_col == 0:
        return np.zeros((0, 0), dtype=bool), 0, 0

    populated = [
        (cell.row, cell.column)
        for row in ws.iter_rows(values_only=False)
        for cell in row
        if cell.value is not None and cell.value != ""
    ]
    if not populated:
        return np.zeros((0, 0), dtype=bool), 0, 0

    # Single pass for all four bounds rather than four separate min()/max() passes.
    min_row = min_col = float("inf")
    max_row = max_col = 0
    for r, c in populated:
        if r < min_row:
            min_row = r
        if r > max_row:
            max_row = r
        if c < min_col:
            min_col = c
        if c > max_col:
            max_col = c

    mat = np.zeros((max_row - min_row + 1, max_col - min_col + 1), dtype=bool)
    for r, c in populated:
        mat[r - min_row, c - min_col] = True
    return mat, min_row - 1, min_col - 1


def extract_file(path: str | Path, config: ExtractionConfig | None = None, file_label: str | None = None) -> list[TableRecord]:
    """Extract every table on every sheet of a single xlsx file.

    Raises CorruptFileError / PasswordProtectedError (see models.py) on
    files that can't be read at all -- callers doing batch processing should
    catch these (and any other exception) per-file and keep going.
    """
    path = Path(path)
    config = config or ExtractionConfig()
    file_label = file_label or path.name

    raw_bytes = load_workbook_bytes(path, config)

    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
    except Exception as exc:
        raise CorruptFileError(f"openpyxl failed to load {path.name}: {exc}") from exc

    calamine_sheet_names: set[str] = set()
    try:
        calamine_wb: CalamineWorkbook | None = CalamineWorkbook.from_filelike(io.BytesIO(raw_bytes))
        calamine_sheet_names = set(calamine_wb.sheet_names)
    except Exception as exc:
        logger.warning("calamine failed to open %s (%s); falling back to openpyxl for detection scan", path.name, exc)
        calamine_wb = None

    records: list[TableRecord] = []
    for ws in wb.worksheets:
        defined = defined_table_regions(ws)

        occupancy_result = None
        if calamine_wb is not None and ws.title in calamine_sheet_names:
            try:
                occupancy_result = build_occupancy_matrix(calamine_wb.get_sheet_by_name(ws.title))
            except Exception as exc:
                logger.warning("calamine failed to scan sheet %r in %s (%s); falling back", ws.title, path.name, exc)
        if occupancy_result is None:
            occupancy_result = _occupancy_from_openpyxl(ws)
        occupancy, row_offset, col_offset = occupancy_result
        occupancy = apply_merge_occupancy(occupancy, ws, row_offset, col_offset)

        heuristic = heuristic_table_regions(occupancy, defined, config, row_offset, col_offset)
        merge_map = build_merge_value_map(ws)

        for region in [*defined, *heuristic]:
            records.extend(build_table_records(ws, region, file_label, merge_map, config))

    return records

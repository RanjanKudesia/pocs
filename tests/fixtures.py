"""Builders for synthetic .xlsx fixtures used across the test suite."""

from __future__ import annotations

import datetime
from pathlib import Path

import openpyxl
from openpyxl.worksheet.table import Table, TableColumn, TableStyleInfo


def make_defined_table(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["ID", "Name", "Amount"])
    for i in range(1, 6):
        ws.append([i, f"Item{i}", i * 1.5])
    table = Table(displayName="MyTable", ref="A1:C6")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight1", showRowStripes=True)
    ws.add_table(table)
    wb.save(path)
    return path


def make_adhoc_table(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["ID", "Name", "Score"])
    for i in range(1, 8):
        ws.append([i, f"Person{i}", 10 + i])
    wb.save(path)
    return path


def make_multi_table_different_columns(path: Path) -> Path:
    """Two spatially separate ad-hoc tables on one sheet (different column ranges)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["ID", "Name", "Score"])
    for i in range(1, 5):
        ws.append([i, f"Person{i}", 10 + i])
    # Second table, offset to columns E:F, same row range.
    ws["E1"] = "Code"
    ws["F1"] = "Qty"
    for i in range(2, 6):
        ws[f"E{i}"] = f"C{i}"
        ws[f"F{i}"] = i * 2
    wb.save(path)
    return path


def make_two_tables_one_blank_row(path: Path) -> Path:
    """Two tables in the same column range, separated by exactly one blank row."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    # Table 1: rows 1-3 (header + 2 data rows)
    ws.append(["ID", "Name", "Score"])
    ws.append([1, "Alice", 90])
    ws.append([2, "Bob", 85])
    # row 4 intentionally left blank
    ws.append([])
    # Table 2: rows 5-7
    ws.append(["Code", "Region", "Total"])
    ws.append(["A1", "North", 100])
    ws.append(["A2", "South", 200])
    wb.save(path)
    return path


def make_merged_header(path: Path) -> Path:
    """A header row with a 2-column merge, plus a merged cell inside the data body."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = "ID"
    ws["B1"] = "Region"
    ws.merge_cells("B1:C1")
    data = [
        [1, "North", None, "Cat-A"],
        [2, "North", None, "Cat-A"],
        [3, "South", None, "Cat-B"],
    ]
    for r_idx, row in enumerate(data, start=2):
        for c_idx, val in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=val)
    # Merge the category cell (col D) across the two "North" rows in the body.
    ws.merge_cells("D2:D3")
    wb.save(path)
    return path


def make_empty_sheet(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Empty"
    wb.save(path)
    return path


def make_datetime_column(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["ID", "When", "Active"])
    ws.append([1, datetime.datetime(2024, 1, 1), True])
    ws.append([2, datetime.datetime(2024, 1, 2), False])
    ws.append([3, datetime.datetime(2024, 1, 3), True])
    wb.save(path)
    return path


def make_offset_table(path: Path, start_row: int = 500, start_col: int = 30) -> Path:
    """A small table anchored far from A1 -- used to check that occupancy
    detection crops to the used range instead of allocating from A1."""
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    col_letter = get_column_letter(start_col)
    ws[f"{col_letter}{start_row}"] = "ID"
    ws[f"{get_column_letter(start_col + 1)}{start_row}"] = "Name"
    for i in range(1, 6):
        ws[f"{col_letter}{start_row + i}"] = i
        ws[f"{get_column_letter(start_col + 1)}{start_row + i}"] = f"Item{i}"
    wb.save(path)
    return path


def make_large_sheet(path: Path, n_rows: int = 5000, n_cols: int = 15) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Big"
    ws.append([f"col_{c}" for c in range(n_cols)])
    for r in range(n_rows):
        ws.append([r + c for c in range(n_cols)])
    wb.save(path)
    return path


def make_l_shaped_layout(path: Path) -> Path:
    """Two stacked tables in columns A-C (one blank row between them) beside
    one tall table in columns E-G that spans all rows. The blank row between
    the stacked pair does NOT run across the tall neighbor, so only a
    fixpoint split (col gap first, then re-check rows) separates all three."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    for r in range(1, 4):  # table A: rows 1-3, cols A-C
        for c in range(1, 4):
            ws.cell(row=r, column=c, value=f"a{r}{c}" if r == 1 else r * c)
    for r in range(5, 8):  # table B: rows 5-7, cols A-C
        for c in range(1, 4):
            ws.cell(row=r, column=c, value=f"b{r}{c}" if r == 5 else r * c)
    for r in range(1, 8):  # table C: rows 1-7, cols E-G
        for c in range(5, 8):
            ws.cell(row=r, column=c, value=f"c{r}{c}" if r == 1 else r * c)
    wb.save(path)
    return path


def make_defined_header_only(path: Path) -> Path:
    """A defined Excel Table whose range is just its header row."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["ID", "Name", "Amount"])
    ws.add_table(Table(displayName="HeaderOnly", ref="A1:C1"))
    wb.save(path)
    return path


def make_defined_no_header_row(path: Path) -> Path:
    """A defined Excel Table with headerRowCount=0: every row in the range is
    data; the column names live only in the Table's declaration."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append([1, "Alice", 10.5])
    ws.append([2, "Bob", 20.0])
    table = Table(displayName="NoHeader", ref="A1:C2")
    table.headerRowCount = 0
    table.tableColumns = [
        TableColumn(id=i, name=name) for i, name in enumerate(["ID", "Name", "Amount"], start=1)
    ]
    ws.add_table(table)
    wb.save(path)
    return path


def make_merged_banner_title(path: Path) -> Path:
    """A title merged across the full top of a table (A1:E1 over a 2-col
    table) -- the classic banner layout the density heuristic can't catch."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = "Quarterly Report"
    ws.merge_cells("A1:E1")
    ws["A2"] = "ID"
    ws["B2"] = "Name"
    for i, (num, name) in enumerate([(1, "x"), (2, "y"), (3, "z")], start=3):
        ws.cell(row=i, column=1, value=num)
        ws.cell(row=i, column=2, value=name)
    wb.save(path)
    return path


def make_glued_tables_no_gap(path: Path) -> Path:
    """Two tables in the same column range with *zero* blank row between them
    -- the row/column-gap splitting in detection.py has no gap to find here,
    so by default this reads as one (malformed) table; with
    ExtractionConfig(detect_internal_headers=True) it should split in two."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    rows = [
        ["ID", "Name", "Score"],
        [1, "Alice", 90],
        [2, "Bob", 85],
        ["Code", "Region", "Total"],
        ["A1", "North", 100],
        ["A2", "South", 200],
    ]
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, v in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=v)
    wb.save(path)
    return path


def make_sparse_data_row_false_header(path: Path) -> Path:
    """One genuine table where a data row is missing its numeric values,
    leaving only string cells populated -- demonstrates the known
    false-positive risk of ExtractionConfig(detect_internal_headers=True):
    a sparse all-string data row can look like a second header."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    rows = [
        ["ID", "Name", "Age"],
        [1, "Alice", 30],
        [None, "Bob", None],  # missing ID/Age -- only "Bob" is non-null, so density is 1.0
        [3, "Cara", 25],
    ]
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, v in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=v)
    wb.save(path)
    return path


def make_title_then_header(path: Path) -> Path:
    """A leading row with a single non-string value (e.g. a report year)
    above the real header row -- exercises the leading-title-row-drop
    heuristic (low string-density row followed by a high-density one)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.cell(row=1, column=3, value=2024)  # low string-density: one numeric value
    for c, h in enumerate(["ID", "Name", "Score"], start=1):
        ws.cell(row=2, column=c, value=h)
    data = [[1, "Alice", 90], [2, "Bob", 85], [3, "Cara", 95]]
    for r_idx, row in enumerate(data, start=3):
        for c_idx, v in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=v)
    wb.save(path)
    return path


def make_header_only_row(path: Path) -> Path:
    """A single multi-column row with no data rows below it -- a lone label
    by default (min_rows=2), but a legitimate header-only table when a
    caller explicitly configures min_rows=1."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["ID", "Name", "Score"])
    wb.save(path)
    return path


def make_single_trivial(path: Path) -> Path:
    """Single sheet, single cell -- should not be detected as a table (too trivial)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"] = "just a label"
    wb.save(path)
    return path

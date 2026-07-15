import io

import fixtures
import numpy as np
import openpyxl
from python_calamine import CalamineWorkbook

from excel_extraction.detection import TableRegion, build_occupancy_matrix, heuristic_table_regions
from excel_extraction.models import ExtractionConfig, TableSource


def test_single_island_detected():
    occupancy = np.ones((5, 3), dtype=bool)
    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig())
    assert len(regions) == 1
    r = regions[0]
    assert (r.min_row, r.max_row, r.min_col, r.max_col) == (1, 5, 1, 3)
    assert r.source is TableSource.HEURISTIC
    assert r.range_str == "A1:C5"


def test_two_islands_far_apart_stay_separate():
    occupancy = np.zeros((10, 3), dtype=bool)
    occupancy[0:3, :] = True
    occupancy[6:9, :] = True
    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig())
    assert sorted((r.min_row, r.max_row) for r in regions) == [(1, 3), (7, 9)]


def test_two_tables_separated_by_one_blank_row_are_not_merged():
    """Dilation bridges the single blank row into one connected component,
    but the split-on-internal-blank-row pass must break it back into two
    separate table regions."""
    occupancy = np.zeros((7, 3), dtype=bool)
    occupancy[0:3, :] = True  # table 1: rows 1-3
    # row index 3 (row 4, 1-indexed) is blank
    occupancy[4:7, :] = True  # table 2: rows 5-7

    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig(dilate_gaps=True))
    assert sorted((r.min_row, r.max_row) for r in regions) == [(1, 3), (5, 7)]


def test_dilate_disabled_still_separates_one_blank_row_tables():
    occupancy = np.zeros((7, 3), dtype=bool)
    occupancy[0:3, :] = True
    occupancy[4:7, :] = True
    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig(dilate_gaps=False))
    assert sorted((r.min_row, r.max_row) for r in regions) == [(1, 3), (5, 7)]


def test_defined_table_area_is_excluded_from_heuristic_pass():
    occupancy = np.ones((5, 5), dtype=bool)
    covered = [
        TableRegion(source=TableSource.DEFINED_TABLE, min_row=1, max_row=5, min_col=1, max_col=2, table_name="T1")
    ]
    regions = heuristic_table_regions(occupancy, covered=covered, config=ExtractionConfig())
    assert len(regions) == 1
    r = regions[0]
    assert (r.min_col, r.max_col) == (3, 5)


def test_single_row_region_is_filtered_as_trivial():
    occupancy = np.zeros((5, 3), dtype=bool)
    occupancy[0, :] = True  # just one populated row -- a label/title, not a table
    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig())
    assert regions == []


def test_empty_occupancy_yields_no_regions():
    occupancy = np.zeros((0, 0), dtype=bool)
    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig())
    assert regions == []


def test_l_shaped_layout_splits_all_three_tables():
    """Two stacked tables (blank row between) beside one tall table: the
    blank row doesn't span the tall neighbor, so a single row-then-col split
    pass would leave the stacked pair merged -- the fixpoint split must
    separate all three."""
    occupancy = np.zeros((7, 7), dtype=bool)
    occupancy[0:3, 0:3] = True  # table A: rows 1-3, cols A-C
    occupancy[4:7, 0:3] = True  # table B: rows 5-7, cols A-C
    occupancy[0:7, 4:7] = True  # table C: rows 1-7, cols E-G

    regions = heuristic_table_regions(occupancy, covered=[], config=ExtractionConfig())
    assert sorted(r.range_str for r in regions) == ["A1:C3", "A5:C7", "E1:G7"]


def test_occupancy_matrix_is_cropped_to_used_range_not_anchored_at_a1(tmp_path):
    path = fixtures.make_offset_table(tmp_path / "offset.xlsx", start_row=500, start_col=30)
    wb = openpyxl.load_workbook(path)
    calamine_wb = CalamineWorkbook.from_filelike(io.BytesIO(path.read_bytes()))
    sheet = calamine_wb.get_sheet_by_name(wb.sheetnames[0])

    occupancy, row_offset, col_offset = build_occupancy_matrix(sheet)

    # The table is only 6 rows x 2 cols; a naive A1-anchored matrix would be
    # ~500 rows x 31 cols instead.
    assert occupancy.shape == (6, 2)
    assert row_offset == 499  # 0-indexed: row 500 is index 499
    assert col_offset == 29  # 0-indexed: column 30 (AD) is index 29


def test_fully_covered_sheet_yields_no_heuristic_regions():
    occupancy = np.ones((5, 5), dtype=bool)
    covered = [
        TableRegion(source=TableSource.DEFINED_TABLE, min_row=1, max_row=5, min_col=1, max_col=5, table_name="T1")
    ]
    regions = heuristic_table_regions(occupancy, covered=covered, config=ExtractionConfig())
    assert regions == []

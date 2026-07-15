
import fixtures
import pytest

from excel_extraction import ExtractionConfig, extract_file
from excel_extraction.models import CorruptFileError, MergePolicy, TableSource


def test_defined_table_is_extracted_authoritatively(tmp_path):
    path = fixtures.make_defined_table(tmp_path / "defined.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.source is TableSource.DEFINED_TABLE
    assert r.table_name == "MyTable"
    assert r.range == "A1:C6"
    assert r.headers == ["ID", "Name", "Amount"]
    assert r.n_rows == 5
    assert r.dtypes["ID"] == "int"
    assert r.dtypes["Amount"] == "float"
    assert r.data[0] == {"ID": 1, "Name": "Item1", "Amount": 1.5}


def test_adhoc_table_is_detected_heuristically(tmp_path):
    path = fixtures.make_adhoc_table(tmp_path / "adhoc.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.source is TableSource.HEURISTIC
    assert r.table_name is None
    assert r.headers == ["ID", "Name", "Score"]
    assert r.n_rows == 7


def test_multi_table_different_columns(tmp_path):
    path = fixtures.make_multi_table_different_columns(tmp_path / "multi.xlsx")
    records = extract_file(path)
    assert len(records) == 2
    ranges = sorted(r.range for r in records)
    assert ranges == ["A1:C5", "E1:F5"]


def test_two_tables_separated_by_one_blank_row(tmp_path):
    path = fixtures.make_two_tables_one_blank_row(tmp_path / "blankrow.xlsx")
    records = extract_file(path)
    assert len(records) == 2
    records = sorted(records, key=lambda r: r.range)
    assert records[0].headers == ["ID", "Name", "Score"]
    assert records[1].headers == ["Code", "Region", "Total"]


def test_empty_sheet_returns_no_tables(tmp_path):
    path = fixtures.make_empty_sheet(tmp_path / "empty.xlsx")
    records = extract_file(path)
    assert records == []


def test_single_trivial_cell_is_not_a_table(tmp_path):
    path = fixtures.make_single_trivial(tmp_path / "trivial.xlsx")
    records = extract_file(path)
    assert records == []


def test_merged_header_ffill_default(tmp_path):
    path = fixtures.make_merged_header(tmp_path / "merged.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    # B1:C1 merged as "Region" -> two header cells, deduped.
    assert r.headers == ["ID", "Region", "Region_2", "column_4"]
    # Merged data-body cell (D2:D3) forward-filled to both rows.
    assert r.data[0]["column_4"] == "Cat-A"
    assert r.data[1]["column_4"] == "Cat-A"
    assert r.data[2]["column_4"] == "Cat-B"


def test_merged_header_blank_policy(tmp_path):
    path = fixtures.make_merged_header(tmp_path / "merged_blank.xlsx")
    config = ExtractionConfig(merge_policy=MergePolicy.BLANK)
    records = extract_file(path, config=config)
    r = records[0]
    assert r.headers[1] == "Region"
    assert r.headers[2] == "column_3"  # non-anchor merge cell was None -> synthesized name
    assert r.data[1]["column_4"] is None  # non-anchor merged data cell left blank


def test_datetime_and_bool_columns(tmp_path):
    path = fixtures.make_datetime_column(tmp_path / "dt.xlsx")
    records = extract_file(path)
    r = records[0]
    assert r.dtypes["When"] == "datetime"
    assert r.dtypes["Active"] == "bool"
    assert r.data[0]["When"] == "2024-01-01T00:00:00"


def test_deterministic_ids_across_runs(tmp_path):
    path = fixtures.make_adhoc_table(tmp_path / "adhoc.xlsx")
    first = extract_file(path)
    second = extract_file(path)
    assert [r.id for r in first] == [r.id for r in second]


def test_corrupt_file_raises(tmp_path):
    path = tmp_path / "garbage.xlsx"
    path.write_bytes(b"this is not a zip or ole file at all")
    with pytest.raises(CorruptFileError):
        extract_file(path)


def test_glued_tables_are_one_table_by_default(tmp_path):
    path = fixtures.make_glued_tables_no_gap(tmp_path / "glued.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    assert records[0].headers == ["ID", "Name", "Score"]
    assert records[0].n_rows == 5  # everything below the first header, including the second table


def test_detect_internal_headers_splits_glued_tables(tmp_path):
    path = fixtures.make_glued_tables_no_gap(tmp_path / "glued.xlsx")
    records = extract_file(path, config=ExtractionConfig(detect_internal_headers=True))
    assert len(records) == 2
    records = sorted(records, key=lambda r: r.range)
    assert records[0].headers == ["ID", "Name", "Score"]
    assert records[0].n_rows == 2
    assert records[0].range == "A1:C3"
    assert records[1].headers == ["Code", "Region", "Total"]
    assert records[1].n_rows == 2
    assert records[1].range == "A4:C6"
    assert records[1].warnings == ["split_from_internal_header_row"]


def test_detect_internal_headers_known_false_positive_on_sparse_data_row(tmp_path):
    """Pins the documented false-positive tradeoff of detect_internal_headers:
    a data row missing its numeric values (leaving only strings) can be
    misread as a second header. Off by default for exactly this reason."""
    path = fixtures.make_sparse_data_row_false_header(tmp_path / "sparse.xlsx")

    default_records = extract_file(path)
    assert len(default_records) == 1
    assert default_records[0].n_rows == 3

    split_records = extract_file(path, config=ExtractionConfig(detect_internal_headers=True))
    assert len(split_records) == 2  # incorrectly split -- known tradeoff, not a bug to "fix" blindly


def test_defined_header_only_table_is_kept(tmp_path):
    """Defined Tables are authoritative: even one with zero data rows must
    be extracted, not dropped by the min_rows trivial-region filter."""
    path = fixtures.make_defined_header_only(tmp_path / "defined_header_only.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.source is TableSource.DEFINED_TABLE
    assert r.table_name == "HeaderOnly"
    assert r.headers == ["ID", "Name", "Amount"]
    assert r.n_rows == 0
    assert r.data == []


def test_defined_table_with_hidden_header_uses_declared_column_names(tmp_path):
    path = fixtures.make_defined_no_header_row(tmp_path / "defined_no_header.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.headers == ["ID", "Name", "Amount"]  # from the Table declaration
    assert r.n_rows == 2  # both rows are data, none consumed as a header
    assert r.data[0] == {"ID": 1, "Name": "Alice", "Amount": 10.5}


def test_merged_banner_title_is_dropped(tmp_path):
    """A title merged across the full top of a table reads as 100% string
    density under ffill, so the density heuristic can't catch it -- the
    merge topology check must."""
    path = fixtures.make_merged_banner_title(tmp_path / "banner.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.headers == ["ID", "Name"]
    assert r.n_rows == 3
    assert r.range == "A2:B5"
    assert any(w.startswith("dropped_leading_row_as_title:") and "Quarterly Report" in w for w in r.warnings)


def test_l_shaped_layout_end_to_end(tmp_path):
    path = fixtures.make_l_shaped_layout(tmp_path / "l_shaped.xlsx")
    records = extract_file(path)
    assert sorted(r.range for r in records) == ["A1:C3", "A5:C7", "E1:G7"]


def test_config_validation_rejects_bad_values():
    with pytest.raises(ValueError):
        ExtractionConfig(min_rows=0)
    with pytest.raises(ValueError):
        ExtractionConfig(min_cols=0)
    with pytest.raises(ValueError):
        ExtractionConfig(header_density_threshold=1.5)


def test_leading_title_row_is_dropped_and_its_text_preserved_in_warnings(tmp_path):
    path = fixtures.make_title_then_header(tmp_path / "title.xlsx")
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.headers == ["ID", "Name", "Score"]
    assert r.n_rows == 3
    assert r.range == "A2:C5"  # row 1 (the title) dropped from the reported range
    assert len(r.warnings) == 1
    assert r.warnings[0].startswith("dropped_leading_row_as_title:")
    assert "2024" in r.warnings[0]


def test_header_only_row_dropped_by_default_but_kept_with_min_rows_1(tmp_path):
    path = fixtures.make_header_only_row(tmp_path / "header_only.xlsx")

    assert extract_file(path) == []  # default min_rows=2 treats it as a lone label

    records = extract_file(path, config=ExtractionConfig(min_rows=1))
    assert len(records) == 1
    assert records[0].headers == ["ID", "Name", "Score"]
    assert records[0].n_rows == 0


def test_table_far_from_a1_is_detected_at_correct_absolute_range(tmp_path):
    path = fixtures.make_offset_table(tmp_path / "offset.xlsx", start_row=500, start_col=30)
    records = extract_file(path)
    assert len(records) == 1
    r = records[0]
    assert r.range == "AD500:AE505"
    assert r.headers == ["ID", "Name"]
    assert r.n_rows == 5


def test_large_sheet_detected_within_reasonable_time(tmp_path):
    import time

    path = fixtures.make_large_sheet(tmp_path / "large.xlsx", n_rows=5000, n_cols=15)
    start = time.time()
    records = extract_file(path)
    elapsed = time.time() - start
    assert len(records) == 1
    assert records[0].n_rows == 5000
    assert records[0].n_cols == 15
    assert elapsed < 30

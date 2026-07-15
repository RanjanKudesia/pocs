from excel_extraction.markdown_export import render_file_markdown, render_table_markdown
from excel_extraction.models import TableRecord, TableSource


def _make_record(**overrides) -> TableRecord:
    defaults = dict(
        id="abc123",
        file="report.xlsx",
        sheet="Sheet1",
        range="A1:C3",
        source=TableSource.HEURISTIC,
        table_name=None,
        n_rows=2,
        n_cols=3,
        headers=["ID", "Name", "Note"],
        dtypes={"ID": "int", "Name": "string", "Note": "string"},
        data=[{"ID": 1, "Name": "Alice", "Note": "ok"}, {"ID": 2, "Name": "Bob", "Note": "fine"}],
        warnings=[],
    )
    defaults.update(overrides)
    return TableRecord(**defaults)


def test_render_table_markdown_has_metadata_and_data():
    record = _make_record()
    md = render_table_markdown(record, index=1)

    assert "## Table 1 — Sheet1!A1:C3" in md
    assert "- **ID:** `abc123`" in md
    assert "- **Source:** heuristic" in md
    assert "- **Rows x Cols:** 2 x 3" in md
    assert "- **Headers:** `ID`, `Name`, `Note`" in md
    assert "- **Dtypes:** `ID`: int, `Name`: string, `Note`: string" in md
    assert "- **Warnings:** none" in md
    assert "| ID | Name | Note |" in md
    assert "| --- | --- | --- |" in md
    assert "| 1 | Alice | ok |" in md
    assert "| 2 | Bob | fine |" in md


def test_defined_table_shows_table_name():
    record = _make_record(source=TableSource.DEFINED_TABLE, table_name="MyTable")
    md = render_table_markdown(record, index=1)
    assert "- **Source:** defined_table (table name: `MyTable`)" in md


def test_warnings_are_joined():
    record = _make_record(warnings=["dropped_leading_row_as_title: '2024'", "split_from_internal_header_row"])
    md = render_table_markdown(record, index=1)
    assert "- **Warnings:** dropped_leading_row_as_title: '2024'; split_from_internal_header_row" in md


def test_pipe_and_newline_in_cell_are_escaped():
    record = _make_record(
        headers=["Name", "Bio"],
        data=[{"Name": "A|B", "Bio": "line1\nline2"}],
        n_rows=1,
        n_cols=2,
    )
    md = render_table_markdown(record, index=1)
    assert "A\\|B" in md
    assert "line1<br>line2" in md
    assert "line1\nline2" not in md  # raw newline would have broken the table row


def test_none_value_renders_as_empty_cell():
    record = _make_record(headers=["ID", "Name"], data=[{"ID": 1, "Name": None}], n_rows=1, n_cols=2)
    md = render_table_markdown(record, index=1)
    assert "| 1 |  |" in md


def test_row_cap_truncates_and_notes_it():
    data = [{"ID": i, "Name": f"n{i}", "Note": "x"} for i in range(10)]
    record = _make_record(data=data, n_rows=10)
    md = render_table_markdown(record, index=1, max_rows=3)
    assert "| 0 | n0 | x |" in md
    assert "| 2 | n2 | x |" in md
    assert "| 3 | n3 | x |" not in md
    assert "_... showing 3 of 10 rows ..._" in md


def test_max_rows_zero_means_unlimited():
    data = [{"ID": i, "Name": f"n{i}", "Note": "x"} for i in range(10)]
    record = _make_record(data=data, n_rows=10)
    md = render_table_markdown(record, index=1, max_rows=0)
    assert "| 9 | n9 | x |" in md
    assert "showing" not in md


def test_huge_cell_is_truncated_with_marker():
    huge = "x" * 1_000_000
    record = _make_record(headers=["ID", "Blob"], data=[{"ID": 1, "Blob": huge}], n_rows=1, n_cols=2)
    md = render_table_markdown(record, index=1)
    assert len(md) < 5_000  # a megabyte cell must not produce a megabyte of markdown
    assert "... (+999,500 more chars)" in md


def test_huge_header_is_truncated_in_metadata():
    huge_header = "h" * 10_000
    record = _make_record(
        headers=[huge_header, "Name"],
        dtypes={huge_header: "string", "Name": "string"},
        data=[{huge_header: "a", "Name": "b"}],
        n_rows=1,
        n_cols=2,
    )
    md = render_table_markdown(record, index=1)
    assert len(md) < 10_000
    assert "more chars)" in md


def test_max_cell_chars_zero_means_unlimited():
    huge = "x" * 10_000
    record = _make_record(headers=["Blob"], data=[{"Blob": huge}], n_rows=1, n_cols=1)
    md = render_table_markdown(record, index=1, max_cell_chars=0)
    assert huge in md


def test_render_file_markdown_empty_list():
    md = render_file_markdown([], "empty.xlsx")
    assert md == "# empty.xlsx\n\nNo tables detected.\n"


def test_render_file_markdown_multiple_tables_in_order():
    record1 = _make_record(sheet="Sheet1", range="A1:C3")
    record2 = _make_record(sheet="Sheet2", range="E1:F5", headers=["Code", "Qty"], data=[{"Code": "A1", "Qty": 5}])
    md = render_file_markdown([record1, record2], "report.xlsx")

    assert md.startswith("# report.xlsx\n\n**2 table(s) found**")
    assert md.index("Table 1 — Sheet1!A1:C3") < md.index("Table 2 — Sheet2!E1:F5")
    assert "\n\n---\n\n" in md

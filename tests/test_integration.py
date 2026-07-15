import json

import fixtures
import pytest

from excel_extraction.cli import run_batch
from excel_extraction.models import ExtractionConfig


def test_full_batch_pipeline_over_a_folder(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()

    fixtures.make_defined_table(input_dir / "defined.xlsx")
    fixtures.make_adhoc_table(input_dir / "adhoc.xlsx")
    fixtures.make_empty_sheet(input_dir / "empty.xlsx")
    (input_dir / "corrupt.xlsx").write_bytes(b"not a real xlsx file")

    summary = run_batch(input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=2)

    assert summary["files_total"] == 4
    assert summary["files_processed"] == 3
    assert summary["files_failed"] == 1
    assert summary["tables_found"] == 2  # defined.xlsx (1) + adhoc.xlsx (1); empty.xlsx has 0

    defined_out = output_dir / "defined.jsonl"
    assert defined_out.exists()
    lines = [json.loads(line) for line in defined_out.read_text().splitlines()]
    assert len(lines) == 1
    record = lines[0]
    assert {"id", "file", "sheet", "range", "source", "table_name", "n_rows", "n_cols", "headers", "dtypes", "data"} <= record.keys()
    assert record["source"] == "defined_table"
    assert record["file"] == "defined.xlsx"

    empty_out = output_dir / "empty.jsonl"
    assert empty_out.exists()
    assert empty_out.read_text() == ""

    error_log = output_dir / "_errors.jsonl"
    assert error_log.exists()
    errors = [json.loads(line) for line in error_log.read_text().splitlines()]
    assert len(errors) == 1
    assert errors[0]["file"] == "corrupt.xlsx"
    assert "CorruptFileError" in errors[0]["error"]


def test_format_markdown_writes_md_not_jsonl(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_defined_table(input_dir / "defined.xlsx")

    summary = run_batch(
        input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=1, output_format="markdown"
    )

    assert summary["tables_found"] == 1
    assert not (output_dir / "defined.jsonl").exists()
    md_path = output_dir / "defined.md"
    assert md_path.exists()
    content = md_path.read_text()
    assert content.startswith("# defined.xlsx")
    assert "## Table 1 — Data!A1:C6" in content
    assert "| ID | Name | Amount |" in content


def test_format_both_writes_jsonl_and_md(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_adhoc_table(input_dir / "adhoc.xlsx")

    summary = run_batch(
        input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=1, output_format="both"
    )

    assert summary["tables_found"] == 1
    assert (output_dir / "adhoc.jsonl").exists()
    assert (output_dir / "adhoc.md").exists()


def test_format_markdown_respects_max_rows(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_large_sheet(input_dir / "big.xlsx", n_rows=50, n_cols=3)

    run_batch(
        input_dir,
        output_dir,
        ExtractionConfig(),
        recursive=False,
        max_workers=1,
        output_format="markdown",
        md_max_rows=5,
    )

    content = (output_dir / "big.md").read_text()
    assert "_... showing 5 of 50 rows ..._" in content


def test_recursive_discovery_preserves_relative_paths(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    nested = input_dir / "sub"
    nested.mkdir(parents=True)

    fixtures.make_adhoc_table(nested / "nested.xlsx")

    summary = run_batch(input_dir, output_dir, ExtractionConfig(), recursive=True, max_workers=1)
    assert summary["files_processed"] == 1
    assert (output_dir / "sub" / "nested.jsonl").exists()


def test_non_recursive_ignores_nested_files(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    nested = input_dir / "sub"
    nested.mkdir(parents=True)
    fixtures.make_adhoc_table(nested / "nested.xlsx")

    summary = run_batch(input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=1)
    assert summary["files_total"] == 0


def test_input_named_errors_does_not_clobber_error_log(tmp_path):
    """An input file named errors.xlsx used to have its table output written
    into the error log; the log is now reserved as _errors.jsonl."""
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_adhoc_table(input_dir / "errors.xlsx")

    summary = run_batch(input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=1)

    assert summary["files_processed"] == 1
    assert (output_dir / "errors.jsonl").exists()  # the file's own table output
    assert (output_dir / "_errors.jsonl").read_text() == ""  # error log untouched


def test_input_named_underscore_errors_is_disambiguated(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_adhoc_table(input_dir / "_errors.xlsx")

    summary = run_batch(input_dir, output_dir, ExtractionConfig(), recursive=False, max_workers=1)

    assert summary["files_processed"] == 1
    assert (output_dir / "_errors.tables.jsonl").exists()
    assert (output_dir / "_errors.jsonl").read_text() == ""


def test_run_batch_rejects_invalid_workers(tmp_path):
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    with pytest.raises(ValueError):
        run_batch(input_dir, tmp_path / "out", ExtractionConfig(), max_workers=0)

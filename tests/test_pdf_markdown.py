import fixtures
import pytest

from excel_extraction.cli import run_batch
from excel_extraction.models import ExtractionConfig
from excel_extraction.pdf_markdown import (
    PdfConversionError,
    excel_to_pdf,
    excel_to_pdf_markdown,
    find_soffice,
)

soffice_available = find_soffice() is not None
needs_soffice = pytest.mark.skipif(not soffice_available, reason="LibreOffice (soffice) not installed")


@needs_soffice
def test_excel_to_pdf_produces_a_pdf(tmp_path):
    xlsx = fixtures.make_adhoc_table(tmp_path / "table.xlsx")
    pdf = excel_to_pdf(xlsx, tmp_path / "out")
    assert pdf.exists()
    assert pdf.read_bytes()[:5] == b"%PDF-"


@needs_soffice
def test_excel_to_pdf_markdown_round_trip(tmp_path):
    xlsx = fixtures.make_adhoc_table(tmp_path / "table.xlsx")
    md = excel_to_pdf_markdown(xlsx)
    # Layout reconstruction is lossy, so only assert recognizable content
    # made it through, not exact table shape.
    assert "Person1" in md
    assert "Score" in md


@needs_soffice
def test_keep_pdf_path_saves_a_copy(tmp_path):
    xlsx = fixtures.make_adhoc_table(tmp_path / "table.xlsx")
    keep = tmp_path / "saved" / "table.pdf"
    excel_to_pdf_markdown(xlsx, keep_pdf_path=keep)
    assert keep.exists()
    assert keep.read_bytes()[:5] == b"%PDF-"


def test_bad_soffice_path_raises_clear_error(tmp_path, monkeypatch):
    xlsx = fixtures.make_adhoc_table(tmp_path / "table.xlsx")
    monkeypatch.setattr("excel_extraction.pdf_markdown.find_soffice", lambda: None)
    with pytest.raises(PdfConversionError, match="not found"):
        excel_to_pdf(xlsx, tmp_path / "out")


@needs_soffice
def test_cli_pdf_markdown_writes_pdf_md_alongside_jsonl(tmp_path):
    input_dir = tmp_path / "in"
    output_dir = tmp_path / "out"
    input_dir.mkdir()
    fixtures.make_adhoc_table(input_dir / "adhoc.xlsx")

    summary = run_batch(
        input_dir, output_dir, ExtractionConfig(), max_workers=1, pdf_markdown=True, keep_pdf=True
    )

    assert summary["files_processed"] == 1
    assert (output_dir / "adhoc.jsonl").exists()  # normal extraction output untouched
    assert (output_dir / "adhoc.pdf.md").exists()
    assert (output_dir / "adhoc.pdf").exists()
    assert "Person1" in (output_dir / "adhoc.pdf.md").read_text()

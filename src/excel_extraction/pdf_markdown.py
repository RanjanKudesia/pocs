"""Excel -> PDF -> Markdown via LibreOffice + LiteParse.

This is a *visual/layout* rendering path, deliberately separate from
markdown_export.py (which renders the structured extraction results):

- markdown_export.py answers "what tables did the detector find, with what
  metadata and values" -- lossless per cell, one section per detected table.
- This module answers "what does the spreadsheet look like when printed" --
  LibreOffice lays the sheet out onto PDF pages, then LiteParse reconstructs
  Markdown from the PDF's spatial text layout. Formatting survives that a
  cell-level extraction can't see (print areas, page ordering), but the
  reconstruction is inherently lossy: wide sheets get split across pages,
  and dense rows can merge or reflow. Treat the output as a readable
  approximation, not a faithful data export.

Requires LibreOffice (`soffice`) on the machine; raises PdfConversionError
with a clear message when it's missing so batch runs degrade per-file
instead of crashing.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from liteparse import LiteParse

from .models import ExcelExtractionError

SOFFICE_CANDIDATES = (
    "soffice",
    "/opt/homebrew/bin/soffice",
    "/usr/local/bin/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/usr/bin/soffice",
)
DEFAULT_TIMEOUT_S = 120


class PdfConversionError(ExcelExtractionError):
    """LibreOffice is missing, timed out, or failed to convert the workbook."""


def find_soffice() -> str | None:
    """Locate the LibreOffice binary, or None if not installed."""
    for candidate in SOFFICE_CANDIDATES:
        resolved = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if resolved:
            return resolved
    return None


def excel_to_pdf(
    xlsx_path: str | Path,
    out_dir: str | Path,
    soffice_path: str | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> Path:
    """Convert one workbook to PDF with headless LibreOffice; returns the PDF path.

    Each call gets its own throwaway `-env:UserInstallation` profile --
    concurrent soffice instances sharing a profile deadlock on the profile
    lock, and this module runs inside parallel worker processes.
    """
    xlsx_path = Path(xlsx_path).resolve()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    soffice = soffice_path or find_soffice()
    if soffice is None:
        raise PdfConversionError(
            "LibreOffice (soffice) not found -- install it (e.g. `brew install --cask libreoffice`) "
            "to use the PDF-markdown path"
        )

    with tempfile.TemporaryDirectory(prefix="soffice_profile_") as profile_dir:
        cmd = [
            soffice,
            "--headless",
            f"-env:UserInstallation=file://{profile_dir}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(xlsx_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise PdfConversionError(f"soffice timed out after {timeout_s}s on {xlsx_path.name}") from exc
        except OSError as exc:  # explicit soffice_path that doesn't exist / isn't executable
            raise PdfConversionError(f"could not run soffice at {soffice!r}: {exc}") from exc

    pdf_path = out_dir / (xlsx_path.stem + ".pdf")
    if proc.returncode != 0 or not pdf_path.exists():
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise PdfConversionError(f"soffice failed to convert {xlsx_path.name}: {detail or 'no output produced'}")
    return pdf_path


def pdf_to_markdown(pdf_path: str | Path) -> str:
    """Render a PDF to Markdown with LiteParse (spatial-layout reconstruction)."""
    parser = LiteParse(output_format="markdown", ocr_enabled=False, quiet=True)
    result = parser.parse(str(pdf_path))
    return result.text


def excel_to_pdf_markdown(
    xlsx_path: str | Path,
    keep_pdf_path: str | Path | None = None,
    soffice_path: str | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> str:
    """Full pipeline: workbook -> PDF (LibreOffice) -> Markdown (LiteParse).

    The intermediate PDF lives in a temp dir unless `keep_pdf_path` names
    where to save a copy. Raises PdfConversionError on conversion problems;
    LiteParse errors propagate as-is.
    """
    xlsx_path = Path(xlsx_path)
    with tempfile.TemporaryDirectory(prefix="excel_pdf_md_") as tmp:
        pdf_path = excel_to_pdf(xlsx_path, tmp, soffice_path=soffice_path, timeout_s=timeout_s)
        markdown = pdf_to_markdown(pdf_path)
        if keep_pdf_path is not None:
            keep_pdf_path = Path(keep_pdf_path)
            keep_pdf_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pdf_path, keep_pdf_path)
    return markdown

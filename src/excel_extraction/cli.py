"""Batch CLI: `python -m excel_extraction --input <dir> --output <dir>`.

Parallelizes across files with ProcessPoolExecutor (CPU-bound work), streams
one JSONL file per input to --output (never holds all files' results in
memory at once), and routes any per-file failure to _errors.jsonl instead of
aborting the run.
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import os
import time
from collections.abc import Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from .extraction import extract_file
from .markdown_export import DEFAULT_MAX_CELL_CHARS, DEFAULT_MAX_ROWS, render_file_markdown
from .models import ExtractionConfig, MergePolicy
from .pdf_markdown import excel_to_pdf, pdf_to_markdown

logger = logging.getLogger("excel_extraction")

OUTPUT_FORMATS = ("jsonl", "markdown", "both")
ERROR_LOG_NAME = "_errors.jsonl"
"""Reserved output filename for the per-file failure log. The leading
underscore keeps it from colliding with the per-file output of an input
named `errors.xlsx` (a real failure mode: table data used to get written
into the error log)."""


@dataclass
class WorkerResult:
    """What one worker process reports back for one input file."""

    file: str
    ok: bool
    error: str | None
    n_tables: int
    jsonl_records: list[dict[str, Any]] | None
    markdown: str | None
    pdf_markdown: str | None = None
    pdf_bytes: bytes | None = None
    pdf_md_error: str | None = None


class BatchSummary(TypedDict):
    """Shape of the dict run_batch returns (and main() prints)."""

    files_total: int
    files_processed: int
    files_failed: int
    tables_found: int
    output_dir: str
    error_log: str | None


def _discover_files(input_path: Path, recursive: bool) -> list[Path]:
    if input_path.is_file():
        return [input_path]
    pattern = "**/*.xlsx" if recursive else "*.xlsx"
    return sorted(p for p in input_path.glob(pattern) if not p.name.startswith("~$"))


def _render_pdf_markdown(path: Path, keep_pdf: bool) -> tuple[str | None, bytes | None, str | None]:
    """Excel -> PDF -> Markdown inside the worker. Non-fatal by design:
    returns (markdown, pdf_bytes, error) so a LibreOffice hiccup on one file
    degrades that file's .pdf.md only, never its extraction outputs."""
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="excel_pdf_md_") as tmp:
            pdf_path = excel_to_pdf(path, tmp)
            pdf_md = pdf_to_markdown(pdf_path)
            pdf_bytes = pdf_path.read_bytes() if keep_pdf else None
        return pdf_md, pdf_bytes, None
    except Exception as exc:  # noqa: BLE001 -- see docstring
        return None, None, f"{type(exc).__name__}: {exc}"


def _worker(
    path_str: str,
    input_root_str: str,
    config: ExtractionConfig,
    output_format: str,
    md_max_rows: int,
    md_max_cell_chars: int,
    pdf_markdown: bool = False,
    keep_pdf: bool = False,
) -> WorkerResult:
    """Runs in a worker process. Never raises: failures are reported in-band
    so one bad file can't take down the ProcessPoolExecutor's result stream.

    Rendering (JSONL dicts / Markdown) happens here, before the TableRecord
    objects would otherwise need to cross the process boundary anyway.
    """
    path = Path(path_str)
    input_root = Path(input_root_str)
    file_label = path.relative_to(input_root).as_posix() if path.is_relative_to(input_root) else path.name
    try:
        records = extract_file(path, config, file_label=file_label)
        jsonl_records = [r.to_dict() for r in records] if output_format in ("jsonl", "both") else None
        markdown = (
            render_file_markdown(records, file_label, max_rows=md_max_rows, max_cell_chars=md_max_cell_chars)
            if output_format in ("markdown", "both")
            else None
        )
        pdf_md = pdf_bytes = pdf_md_error = None
        if pdf_markdown:
            pdf_md, pdf_bytes, pdf_md_error = _render_pdf_markdown(path, keep_pdf)
        return WorkerResult(
            file=file_label,
            ok=True,
            error=None,
            n_tables=len(records),
            jsonl_records=jsonl_records,
            markdown=markdown,
            pdf_markdown=pdf_md,
            pdf_bytes=pdf_bytes,
            pdf_md_error=pdf_md_error,
        )
    except Exception as exc:  # noqa: BLE001 -- one bad file must never kill the batch
        return WorkerResult(
            file=file_label,
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
            n_tables=0,
            jsonl_records=None,
            markdown=None,
        )


class _BatchWriter:
    """Owns the output directory, error log, and counters for one run_batch call."""

    def __init__(self, output_dir: Path):
        self.output_dir = output_dir
        self.error_log_path = output_dir / ERROR_LOG_NAME
        self._known_dirs: set[Path] = {output_dir}
        self._error_log = open(self.error_log_path, "w", encoding="utf-8")
        self.n_ok = self.n_failed = self.n_tables = 0

    def _path_for(self, file_label: str, suffix: str) -> Path:
        out = self.output_dir / Path(file_label).with_suffix(suffix)
        if out == self.error_log_path:  # an input literally named _errors.xlsx
            out = out.with_name(f"{Path(file_label).stem}.tables{suffix}")
        if out.parent not in self._known_dirs:
            out.parent.mkdir(parents=True, exist_ok=True)
            self._known_dirs.add(out.parent)
        return out

    def write_success(self, result: WorkerResult) -> None:
        self.n_ok += 1
        self.n_tables += result.n_tables
        if result.jsonl_records is not None:
            with open(self._path_for(result.file, ".jsonl"), "w", encoding="utf-8") as f:
                for record in result.jsonl_records:
                    f.write(json.dumps(record) + "\n")
        if result.markdown is not None:
            self._path_for(result.file, ".md").write_text(result.markdown, encoding="utf-8")
        if result.pdf_markdown is not None:
            self._path_for(result.file, ".pdf.md").write_text(result.pdf_markdown, encoding="utf-8")
        if result.pdf_bytes is not None:
            self._path_for(result.file, ".pdf").write_bytes(result.pdf_bytes)
        if result.pdf_md_error is not None:
            # Non-fatal: extraction outputs were written; only the .pdf.md is missing.
            self._error_log.write(
                json.dumps({"file": result.file, "error": result.pdf_md_error, "stage": "pdf_markdown", "fatal": False})
                + "\n"
            )
            self._error_log.flush()
            logger.warning("pdf-markdown failed for %s: %s", result.file, result.pdf_md_error)
        logger.info("processed %s -> %d table(s)", result.file, result.n_tables)

    def write_failure(self, file_label: str, error: str) -> None:
        self.n_failed += 1
        self._error_log.write(json.dumps({"file": file_label, "error": error}) + "\n")
        self._error_log.flush()
        logger.error("failed %s: %s", file_label, error)

    def close(self) -> None:
        self._error_log.close()


def run_batch(
    input_path: Path,
    output_dir: Path,
    config: ExtractionConfig,
    recursive: bool = False,
    max_workers: int | None = None,
    output_format: str = "jsonl",
    md_max_rows: int = DEFAULT_MAX_ROWS,
    md_max_cell_chars: int = DEFAULT_MAX_CELL_CHARS,
    pdf_markdown: bool = False,
    keep_pdf: bool = False,
) -> BatchSummary:
    if output_format not in OUTPUT_FORMATS:
        raise ValueError(f"output_format must be one of {OUTPUT_FORMATS}, got {output_format!r}")
    if max_workers is not None and max_workers < 1:
        raise ValueError(f"max_workers must be >= 1, got {max_workers}")

    input_root = input_path if input_path.is_dir() else input_path.parent
    files = _discover_files(input_path, recursive)
    output_dir.mkdir(parents=True, exist_ok=True)

    writer = _BatchWriter(output_dir)
    # Cap in-flight futures: submitting every file upfront would let
    # completed-but-unconsumed results (each holding one file's full rendered
    # output) pile up in memory on very large batches.
    window = (max_workers or os.cpu_count() or 4) * 4
    files_iter = iter(files)

    try:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            in_flight: dict[Future[WorkerResult], Path] = {}

            def _submit(paths: Iterable[Path]) -> None:
                for p in paths:
                    try:
                        fut = pool.submit(
                            _worker, str(p), str(input_root), config, output_format,
                            md_max_rows, md_max_cell_chars, pdf_markdown, keep_pdf,
                        )
                    except Exception as exc:  # pool already broken -- record, keep draining
                        writer.write_failure(p.name, f"{type(exc).__name__}: could not submit ({exc})")
                        continue
                    in_flight[fut] = p

            _submit(itertools.islice(files_iter, window))
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for fut in done:
                    path = in_flight.pop(fut)
                    try:
                        result = fut.result()
                    except Exception as exc:
                        # The worker process died hard (segfault, OOM-kill):
                        # _worker's in-band error handling never got to run.
                        # Log which file was in flight and keep draining --
                        # one hostile file must not kill the batch.
                        writer.write_failure(path.name, f"{type(exc).__name__}: worker crashed ({exc})")
                        continue
                    if result.ok:
                        writer.write_success(result)
                    else:
                        writer.write_failure(result.file, result.error or "unknown error")
                _submit(itertools.islice(files_iter, window - len(in_flight)))
    finally:
        writer.close()

    return BatchSummary(
        files_total=len(files),
        files_processed=writer.n_ok,
        files_failed=writer.n_failed,
        tables_found=writer.n_tables,
        output_dir=str(output_dir),
        error_log=str(writer.error_log_path) if writer.n_failed else None,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="excel-extraction", description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="An .xlsx file or a directory of .xlsx files")
    parser.add_argument("--output", required=True, type=Path, help="Output directory for JSONL results")
    parser.add_argument("--recursive", action="store_true", help="Recurse into subdirectories of --input")
    parser.add_argument("--workers", type=int, default=None, help="Max worker processes (default: os.cpu_count())")
    parser.add_argument("--password", default=None, help="Password to try for encrypted workbooks")
    parser.add_argument(
        "--no-dilate",
        dest="dilate",
        action="store_false",
        default=True,
        help="Disable 1-cell dilation bridging for the heuristic detector",
    )
    parser.add_argument("--merge-policy", choices=[p.value for p in MergePolicy], default=MergePolicy.FFILL.value)
    parser.add_argument(
        "--detect-internal-headers",
        action="store_true",
        default=False,
        help="Split a heuristic region on a second header-like row glued directly under the first "
        "table's data (no blank row/column between them). Off by default: see "
        "ExtractionConfig.detect_internal_headers for the false-positive tradeoff.",
    )
    parser.add_argument(
        "--format",
        choices=OUTPUT_FORMATS,
        default="jsonl",
        help="Output format per file: jsonl (default), markdown, or both",
    )
    parser.add_argument(
        "--markdown-max-rows",
        type=int,
        default=DEFAULT_MAX_ROWS,
        help=f"Cap rows shown per table in Markdown output (default {DEFAULT_MAX_ROWS}); 0 = unlimited",
    )
    parser.add_argument(
        "--markdown-max-cell-chars",
        type=int,
        default=DEFAULT_MAX_CELL_CHARS,
        help=f"Cap characters shown per cell in Markdown output (default {DEFAULT_MAX_CELL_CHARS}); "
        "0 = unlimited. JSONL output is never truncated.",
    )
    parser.add_argument(
        "--pdf-markdown",
        action="store_true",
        default=False,
        help="Additionally render each workbook via LibreOffice to PDF, then to Markdown with "
        "LiteParse, written as <name>.pdf.md. A visual/layout rendering -- lossy, and separate "
        "from --format markdown which renders the structured extraction. Requires LibreOffice.",
    )
    parser.add_argument(
        "--keep-pdf",
        action="store_true",
        default=False,
        help="With --pdf-markdown: also save the intermediate <name>.pdf",
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(message)s")

    if not args.input.exists():
        parser.error(f"--input path does not exist: {args.input}")
    if args.workers is not None and args.workers < 1:
        parser.error(f"--workers must be >= 1, got {args.workers}")

    config = ExtractionConfig(
        merge_policy=MergePolicy(args.merge_policy),
        dilate_gaps=args.dilate,
        password=args.password,
        detect_internal_headers=args.detect_internal_headers,
    )

    start = time.time()
    summary = run_batch(
        args.input,
        args.output,
        config,
        recursive=args.recursive,
        max_workers=args.workers,
        output_format=args.format,
        md_max_rows=args.markdown_max_rows,
        md_max_cell_chars=args.markdown_max_cell_chars,
        pdf_markdown=args.pdf_markdown,
        keep_pdf=args.keep_pdf,
    )
    elapsed = time.time() - start

    print(f"Processed {summary['files_processed']}/{summary['files_total']} file(s) in {elapsed:.1f}s")
    print(f"Failed: {summary['files_failed']}")
    print(f"Tables found: {summary['tables_found']}")
    if summary["error_log"]:
        print(f"See {summary['error_log']} for failure details")

    return 1 if summary["files_total"] and summary["files_processed"] == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())

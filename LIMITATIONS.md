# Known limitations / things to spot-check

Current, unresolved limitations only, ranked roughly by how likely they are
to bite on real-world files. (Resolved issues live in TEST_RESULTS.md's
history, not here.)

## Detection heuristics

- **Header detection is a single string-density comparison, not a general
  classifier.** It only looks at the *first two rows* of a heuristic region
  and only fires when row 0 is clearly below `header_density_threshold`
  (default 0.6) and row 1 is clearly at/above it. A title row that happens
  to contain a couple of numbers (e.g. `"Q1 2024 Report"` split across
  cells with a number in one) or a header row that's mostly numeric codes
  (e.g. all-numeric column IDs) can go either direction unexpectedly. Spot
  check any sheet where the first visible row of a table looks unusual.
  (Full-width merged title banners are handled -- see README "Title
  banners" -- but an *unmerged* title row is still density-guesswork.)
- **No support for multi-row headers.** A table with two stacked header
  rows (e.g. a merged category row above a column-name row, both meant to
  be "the header") will treat only the first row as the header and pull the
  second row into the data body as if it were a regular record. This is
  common in financial/reporting spreadsheets with grouped columns. A merged
  row spanning the table's *full* width is dropped as a title banner rather
  than kept as a header -- but a partial-width merged category row above
  real headers is still not understood as part of a two-row header.
- **Zero-gap adjacent tables need an opt-in with a known false-positive
  mode.** Two tables glued together with no blank row/column between them
  are one connected region geometrically; the content-based split
  (`ExtractionConfig(detect_internal_headers=True)` /
  `--detect-internal-headers`) separates them but is off by default: a
  genuine data row that happens to be missing its numeric values (leaving
  only strings) looks exactly like a second header and would be split on
  incorrectly. `tests/test_extraction.py::test_detect_internal_headers_known_false_positive_on_sparse_data_row`
  pins this failure mode. Only enable it if your tables' data bodies don't
  have that shape.
- **Detached single data rows read as labels.** The default `min_rows=2`
  drops any 1-row region as a title/label. Usually right -- but the
  10-file quality audit (see TEST_RESULTS.md) found one real case where a
  detached `Company A | 1000` data pair one blank row below its table was
  dropped. Recoverable with `ExtractionConfig(min_rows=1)`, at the cost of
  extracting genuine labels as 1-row tables.
- **Pivot-table subtotal/grand-total rows get no special handling.**
  Pivot *output* is picked up like any other ad-hoc table (intended), but
  its subtotal rows appear as ordinary, often-sparse data rows. Floating
  charts are correctly ignored (they aren't cell data).

## Extraction

- **Dtype inference is per-column and value-based, not format-based.** A
  column of numbers formatted as currency or percentages in Excel is
  reported by its underlying numeric type (`int`/`float`), not as a special
  currency/percentage dtype -- Excel's *display* format is not inspected at
  all, only `cell.value`.
- **Merged-cell policy is one global setting, not per-region.** You can't
  currently ask for "ffill in headers, blank in body" in a single run; it's
  one policy for the whole extraction call. If your files need different
  treatment sheet-to-sheet, run the CLI twice with different `--output`
  dirs and reconcile downstream.

## PDF-markdown path (`--pdf-markdown`)

- **Layout reconstruction is inherently lossy.** LibreOffice paginates the
  sheet, then LiteParse rebuilds Markdown from spatial text positions: wide
  sheets split across PDF pages, dense adjacent rows can merge into one
  Markdown row, and column alignment can drift. This path is for eyeballing
  layout / document-oriented pipelines -- the structured outputs (JSONL,
  `--format markdown`) are the faithful ones.
- **Requires LibreOffice on the machine**; conversions are capped at 120s
  per file, and a failure/timeout only skips that file's `.pdf.md`
  (non-fatal `"stage": "pdf_markdown"` entry in `_errors.jsonl`).

## Batch / infra

- **JSONL output has no size guard, so a hostile file can amplify
  enormously.** JSONL is deliberately lossless (no row or cell caps --
  that's what makes it the machine format), which means a shared-strings
  bomb amplifies: Apache POI's `poi_poc-shared-strings.xlsx` is 109 KB on
  disk but expands to a **23 GB** `.jsonl` (3,998 rows x 3 columns x 1 MiB
  of text per cell). Discovered in the 2026-07-15 full-corpus PDF run (see
  TEST_RESULTS.md). The Markdown path caps cells (500 chars) so it's
  immune; if you batch untrusted files with JSONL output, watch disk usage
  or pre-filter files whose sharedStrings.xml is disproportionate to the
  file size.
- **Password handling tries one password against every encrypted file in a
  batch.** There's no per-file password list/mapping; a batch with multiple
  differently-password-protected files needs multiple runs (or a
  preprocessing step that decrypts them first).
- **No retry/backoff for transient I/O errors** (e.g. a file briefly locked
  by another process, a flaky network mount) -- a failure is logged to
  `_errors.jsonl` and that file is not retried within the same run.
- **Large-sheet profiling is a single synthetic 5000-row x 15-column
  fixture** (see `tests/test_extraction.py::test_large_sheet_detected_within_reasonable_time`),
  not a profiled run against something like a 500k-row export. The
  connected-component/labeling path is vectorized (numpy/scipy) and should
  scale reasonably, but this hasn't been verified at that scale.
- **Worker-crash handling is code-reviewed, not test-covered.** A worker
  process dying hard (segfault/OOM) is caught and logged against the
  in-flight file without killing the batch, but there's no automated test
  simulating a segfaulting child process (too flaky to fake reliably).

## Not attempted

- Non-`.xlsx` formats (`.xls`, `.xlsb`, `.ods`) -- calamine can technically
  read some of these, but the pipeline (openpyxl for Tables/merges) is
  xlsx-specific and untested elsewhere.
- Cell formulas: `data_only=True` is used, so extraction reads the last
  *cached* computed value openpyxl finds in the file. A workbook that has
  never been opened/recalculated in Excel (formulas with no cached result)
  will yield `None` for those cells.

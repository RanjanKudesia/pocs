# excel-extraction

Extracts every table -- defined Excel Tables and heuristically-detected
ad-hoc ranges -- on every sheet of `.xlsx` files into structured JSON, with
deterministic IDs so re-running on the same file reproduces the same output.

See [LIMITATIONS.md](LIMITATIONS.md) for known-unreliable edge cases worth
spot-checking on your own files, and [TEST_RESULTS.md](TEST_RESULTS.md) for
the full record of test and validation runs against the 1,182-file
real-world corpus.

## Install

Requires Python >= 3.10. Uses [uv](https://docs.astral.sh/uv/) with a
committed `uv.lock` for reproducible installs.

```bash
cd excel-extraction
uv sync                 # runtime deps only
uv sync --extra dev     # + pytest, for running the test suite
```

Without `uv`, a plain venv + pip also works (dependency versions come from
`pyproject.toml`'s ranges rather than the lockfile's exact pins):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

## CLI usage

```bash
# Single file
uv run python -m excel_extraction --input report.xlsx --output out/

# A directory of files, recursing into subdirectories, 8 worker processes
uv run python -m excel_extraction --input ./batch --output out/ --recursive --workers 8

# Encrypted workbooks: pass a password to try (applied to every file in the batch)
uv run python -m excel_extraction --input ./batch --output out/ --password secret

# Tune the heuristic detector / merged-cell policy
uv run python -m excel_extraction --input ./batch --output out/ --no-dilate --merge-policy blank

# Opt-in: split tables glued together with no blank row/column between them
uv run python -m excel_extraction --input ./batch --output out/ --detect-internal-headers

# Human-readable Markdown instead of (or alongside) JSONL
uv run python -m excel_extraction --input ./batch --output out/ --format markdown
uv run python -m excel_extraction --input ./batch --output out/ --format both --markdown-max-rows 0

# Visual rendering: Excel -> PDF (LibreOffice) -> Markdown (LiteParse), as <name>.pdf.md
uv run python -m excel_extraction --input ./batch --output out/ --pdf-markdown --keep-pdf
```

Also runnable as `excel-extraction --input ... --output ...` once installed
(console script entry point), or as `python -m excel_extraction`.

For each input file `foo.xlsx`, the CLI writes `out/foo.jsonl` and/or
`out/foo.md` depending on `--format` -- one JSON object per line (one line
per detected table) for the former, one Markdown document with every table
in order for the latter (see "Markdown output" below) -- streamed to disk
rather than held in memory. Any file that fails to process (corrupt,
unreadable, wrong password) is logged to `out/_errors.jsonl` with the
filename and error instead of aborting the run. A summary (files
processed/failed, tables found) prints at the end.

### CLI flags

| Flag | Default | Meaning |
|---|---|---|
| `--input` | required | A `.xlsx` file or a directory of them |
| `--output` | required | Output directory for results |
| `--recursive` | off | Recurse into subdirectories of `--input` |
| `--workers` | `os.cpu_count()` | Max worker processes (`ProcessPoolExecutor`) |
| `--password` | none | Password tried against any encrypted workbook in the batch |
| `--no-dilate` | dilation on | Disable the 1-cell dilation bridging pass (see below) |
| `--merge-policy` | `ffill` | `ffill` or `blank` (see "Merged-cell policy") |
| `--detect-internal-headers` | off | Split a region on a second header-like row glued directly under the first table's data (no gap needed) -- has a known false-positive tradeoff, see LIMITATIONS.md |
| `--format` | `jsonl` | `jsonl`, `markdown`, or `both` -- which file(s) to write per input (see "Markdown output") |
| `--markdown-max-rows` | `500` | Cap rows shown per table in Markdown output; `0` = unlimited |
| `--markdown-max-cell-chars` | `500` | Cap characters shown per cell in Markdown output; `0` = unlimited |
| `--pdf-markdown` | off | Also render each workbook via LibreOffice to PDF, then to Markdown with LiteParse, as `<name>.pdf.md` (see "PDF-markdown output") |
| `--keep-pdf` | off | With `--pdf-markdown`: also save the intermediate `<name>.pdf` |
| `--log-level` | `INFO` | Standard `logging` level name |

## Library usage

```python
from excel_extraction import extract_file, render_file_markdown, ExtractionConfig, MergePolicy

records = extract_file("report.xlsx")
for table in records:
    print(table.id, table.sheet, table.range, table.source, table.headers)
    d = table.to_dict()  # plain JSON-serializable dict

# Tuning:
config = ExtractionConfig(
    merge_policy=MergePolicy.BLANK,
    dilate_gaps=False,
    password="secret",
    min_rows=1,  # keep header-only (zero data row) tables instead of dropping them
    detect_internal_headers=True,  # split tables glued together with no blank gap (see LIMITATIONS.md)
)
records = extract_file("report.xlsx", config=config)

# All of a file's tables as one Markdown document (see "Markdown output" below):
markdown = render_file_markdown(records, file_label="report.xlsx", max_rows=0)  # 0 = unlimited rows
```

`extract_file` raises `CorruptFileError` or `PasswordProtectedError` (both
subclasses of `ExcelExtractionError`) for files it can't read at all --
catch these around per-file calls in your own batch code, same as the CLI
does internally.

## Markdown output

`--format markdown` (or `both`) writes one `.md` file per input, with every
table detected in that file rendered one after another in the order found:
a metadata bullet list, then the table's data as a GFM table. This is meant
for humans spot-checking a batch's output, not as a machine-readable format
(use JSONL for that).

```markdown
# report.xlsx

**2 table(s) found**

---

## Table 1 — Sheet1!A1:C6

- **ID:** `db4ef473b6319643`
- **Source:** defined_table (table name: `MyTable`)
- **Sheet:** Sheet1
- **Range:** A1:C6
- **Rows x Cols:** 5 x 3
- **Headers:** `ID`, `Name`, `Amount`
- **Dtypes:** `ID`: int, `Name`: string, `Amount`: float
- **Warnings:** none

| ID | Name | Amount |
| --- | --- | --- |
| 1 | Item1 | 1.5 |
| 2 | Item2 | 3.0 |

---

## Table 2 — Sheet1!E1:F5
...
```

A file with no detected tables gets a one-line `No tables detected.` body
instead of an empty file, so it's still clear at a glance that the file was
processed rather than skipped.

Notes:
- Cell values are escaped for GFM tables: `|` and `\` are backslash-escaped,
  and embedded newlines become `<br>` (a raw newline would otherwise break
  the table row).
- Rows are capped at `max_rows` (CLI: `--markdown-max-rows`, default 500;
  `0` = unlimited) per table, with a `_... showing N of M rows ..._` note
  when truncated -- a literal 5,000-row Markdown table isn't a useful
  spot-check document, so this format intentionally previews rather than
  reproduces very large tables by default.
- Cell text is capped at `max_cell_chars` (CLI: `--markdown-max-cell-chars`,
  default 500; `0` = unlimited) with a `... (+N more chars)` marker. Real
  files exist where a single cell holds over a megabyte of text (Apache
  POI's shared-strings stress files); without this cap one such file's
  markdown came out at 1.5 GB.
- JSONL output is never truncated (rows or cells) -- it's the machine
  format; Markdown is the human preview.

## PDF-markdown output (`--pdf-markdown`)

A second, deliberately separate Markdown path: each workbook is converted
to PDF with headless LibreOffice, then the PDF is rendered to Markdown by
[LiteParse](https://pypi.org/project/liteparse/) (spatial-layout
reconstruction). Written as `<name>.pdf.md` next to the other outputs, and
composable with any `--format`.

When to use which:

- `--format markdown` (`<name>.md`) renders the **structured extraction**:
  one section per detected table, with metadata (ID, range, dtypes,
  warnings) and lossless cell values. Use it to inspect what the detector
  found.
- `--pdf-markdown` (`<name>.pdf.md`) renders **what the spreadsheet looks
  like printed**: LibreOffice lays sheets onto pages, LiteParse
  reconstructs Markdown from the visual layout. No detection metadata; wide
  sheets split across PDF pages, and dense rows can merge or reflow -- it's
  a readable approximation, useful for eyeballing layout or feeding a
  document-oriented RAG pipeline, not a faithful data export.

Notes:

- Requires LibreOffice (`soffice`) on the machine (e.g.
  `brew install --cask libreoffice`). If it's missing or a conversion
  fails/times out (120s cap), that file's `.pdf.md` is skipped with a
  non-fatal entry in `_errors.jsonl` (`"stage": "pdf_markdown"`,
  `"fatal": false`) -- the file's extraction outputs are unaffected.
- Concurrent conversions are safe: each soffice invocation gets its own
  throwaway user profile (shared profiles deadlock).
- Library API: `from excel_extraction import excel_to_pdf_markdown` (full
  pipeline, returns the Markdown string; `keep_pdf_path=` saves the
  intermediate PDF) and `excel_to_pdf` (just the PDF conversion).

## How detection works

For each sheet:

1. **Defined Tables** (`Insert -> Table`, openpyxl `ws.tables`) are read
   first and trusted exactly as-is -- their `ref` range is authoritative and
   never re-detected heuristically.
2. The remaining sheet area is scanned heuristically:
   - A boolean "cell has a value" occupancy matrix is built for the sheet
     (via `python-calamine` for speed; falls back to openpyxl if calamine
     can't read a particular sheet).
   - Cells covered by a defined Table are masked out first.
   - Cells covered by a merged range are treated as occupied across the
     *entire* merge if the merge's anchor cell has a value -- otherwise a
     header merged across several columns (with nothing else populated
     under the extra columns) would look like a blank gap and fracture one
     table into two.
   - `scipy.ndimage.label` runs 4-connected-component labeling on the
     occupancy matrix to find bounding boxes of non-empty regions.
   - **Dilation**: by default, a single-cell binary dilation runs before
     labeling, so an ad-hoc table with one blank internal row/column doesn't
     get split into two components purely due to connectivity. This is
     configurable (`--no-dilate` / `ExtractionConfig(dilate_gaps=False)`).
   - **Un-merging dilated islands**: dilation can just as easily bridge two
     genuinely *separate* tables that happen to sit one blank row (or
     column) apart. So after labeling, every connected component is split
     back apart wherever the *true* (non-dilated) occupancy has a fully
     blank row or column running across it -- iterated to a fixpoint, so a
     column split that exposes a previously-partial row gap (L-shaped
     layouts) triggers a further row split, and vice versa. This is what correctly keeps
     "two tables separated by exactly one blank row" as two tables, while
     still letting real single-row/column gaps *inside* one table survive
     dilation.
   - Trivial regions are dropped: a single populated cell (1 row, 1 column)
     is always dropped as a label, regardless of config. Beyond that,
     regions with fewer than `min_rows` (default 2) rows or `min_cols`
     (default 1) columns are dropped -- e.g. the default `min_rows=2` reads
     a lone row of text with nothing under it as a title/label rather than
     a table, but `ExtractionConfig(min_rows=1)` will keep a genuine
     1-row, multi-column "header only, zero data rows" table instead.
   - **Title banners**: a leading row of a heuristic region that is a
     single-row merge spanning the region's full column width is dropped as
     a title (recorded in `warnings`). This is checked via the merge
     topology because under the ffill policy such a row reads as 100%
     string density and would otherwise masquerade as the header.
   - **Header row**: for heuristic regions, the first row of the bounding
     box is assumed to be the header. If that row's string-density (fraction
     of non-null cells that are strings) is below
     `header_density_threshold` (default 0.6) *and* the next row's is at or
     above it, the first row is instead dropped as a title/caption and the
     next row is used as the header (recorded in the record's `warnings`,
     e.g. `dropped_leading_row_as_title: '2024'`, including the dropped
     row's text). Defined Tables use the first row of their `ref` as the
     header -- unless the Table declares `headerRowCount=0` (hidden header
     row), in which case every row is data and the Table's declared column
     names are used. Defined Tables are also never dropped by the
     trivial-region filter, even with zero data rows.
   - **Internal headers (opt-in)**: `ExtractionConfig(detect_internal_headers=True)`
     additionally scans a heuristic region for a header-like row appearing
     directly after a non-header-like one -- the signature of two tables
     glued together with *zero* blank row/column between them (so the
     row/column-gap splitting above has no gap to find) -- and splits the
     region there. The resulting second-and-later records get
     `warnings: ["split_from_internal_header_row"]`. Off by default: see
     LIMITATIONS.md for the false-positive tradeoff (a data row missing its
     numeric values can look like a second header).

## Unique IDs

`id = sha256(f"{file}|{sheet}|{range}")[:16]` (hex). Deterministic, not a
random UUID -- re-running on the same file/sheet/range reproduces the same
ID, so downstream diffing/re-processing can match records across runs.
`file` is the path relative to the batch's `--input` root (or just the
filename for a single-file run) -- keep that root stable across runs if you
rely on ID stability.

## JSON schema

One record per detected table:

```json
{
  "id": "db4ef473b6319643",
  "file": "report.xlsx",
  "sheet": "Sheet1",
  "range": "A1:H10",
  "source": "defined_table | heuristic",
  "table_name": "MyTable or null",
  "n_rows": 9,
  "n_cols": 8,
  "headers": ["..."],
  "dtypes": {"col": "int|float|bool|datetime|duration|string|mixed|empty"},
  "data": [ { "col": "value", "...": "..." } ],
  "warnings": ["dropped_leading_row_as_title: '2024'"]
}
```

Notes:
- `dtypes` has two categories beyond the ones in the original spec:
  `"empty"` (column is entirely null) and it treats an int+float mix as
  `"float"` rather than `"mixed"` (the natural numeric supertype).
- `datetime`/`date`/`time` values in `data` are serialized as ISO 8601
  strings (`datetime.isoformat()`); `timedelta` as total seconds (float).
- If a header cell is blank, it's synthesized as `column_<n>` (1-indexed
  position); duplicate header names get a `_2`, `_3`, ... suffix so `data`
  dict keys stay unique.
- `warnings` is empty unless something noteworthy happened during
  detection/extraction for that specific table: currently either
  `dropped_leading_row_as_title: '<text>'` (see above) or
  `split_from_internal_header_row` (only when
  `detect_internal_headers=True` finds and splits on a second header row).

## Merged-cell policy

Controlled by `--merge-policy` / `ExtractionConfig.merge_policy`:

- **`ffill` (default)**: every cell covered by a merged range -- in the
  header row *and* the data body -- takes the merge's top-left value. Plain
  openpyxl returns `None` for the non-anchor cells of a merge; this is the
  only place that value comes from otherwise. Chosen as the default because
  merges are overwhelmingly used for header/section labels, and downstream
  consumers expect a fully-populated rectangular grid rather than holes.
- **`blank`**: non-anchor cells are left as `None` (raw openpyxl/Excel
  behavior).

This is one policy applied uniformly to headers and body; there's no
separate "ffill headers only" mode. Table *detection* (finding the
bounding box) is unaffected by this setting either way -- see "Un-merging
dilated islands" above, which always treats a merge with a non-blank anchor
as fully occupied regardless of `merge_policy`.

## Password-protected / corrupt files

- If a file doesn't start with the zip magic bytes (`PK\x03\x04`), it's
  probed with `msoffcrypto-tool` to see if it's an encrypted OLE/CFB
  container.
- If it is, and `--password`/`ExtractionConfig.password` decrypts it
  successfully, extraction proceeds transparently on the decrypted bytes.
- If it is, and no password was given (or the password is wrong), a
  `PasswordProtectedError` is raised (logged + skipped by the CLI, never
  crashes the batch).
- If it's neither a valid zip nor a recognized encrypted container, a
  `CorruptFileError` is raised the same way.

## Batch processing

- `ProcessPoolExecutor` parallelizes across files (CPU-bound work).
- One output file (`.jsonl`, `.md`, or both -- see `--format`) is written
  per input file, as soon as that file finishes -- results for hundreds of
  files are never all held in memory at once. Rendering happens inside the
  worker process, before results cross back to the main process.
- Each file's processing is isolated: an exception anywhere in one file's
  pipeline is caught, logged to `_errors.jsonl` with the filename and error,
  and the batch continues.
- A final summary is printed: files processed, files failed, total tables
  found, elapsed time.

## Testing

```bash
uv run --extra dev pytest -q
```

85 tests covering: ID determinism, dtype inference (including the
bool-is-not-int, int+float-is-float, timedelta-as-duration, and
empty-string-as-blank edge cases), the connected-component
detector in isolation (island splitting/merging, dilation on/off, masking
defined-table areas), merged-cell ffill/blank policies (header *and* data
body), password/corrupt-file handling (mocked, since generating a real
encrypted `.xlsx` fixture needs Excel/COM rather than anything in this
dependency set), a large-sheet (5000x15) performance sanity check, occupancy
cropping for tables anchored far from A1, the `min_rows`/`min_cols` config
knobs, the leading-title-row-drop heuristic (including that its dropped text
is preserved), the opt-in `detect_internal_headers` split (including a
pinned test of its known false-positive tradeoff), the Markdown renderer
(escaping, row-capping/truncation, empty-file and multi-table cases), and
full-pipeline integration tests that run `run_batch` over a small folder
(including a deliberately corrupt file, and each of the `--format` values)
and check the JSONL/Markdown/error-log shape on disk.

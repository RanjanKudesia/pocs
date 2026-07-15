# Test & validation results

Everything this project has been tested against, in one place: the unit
suite, the full-corpus batch runs, the sampled quality audits, and the
defects those runs surfaced (all fixed unless noted; current gaps live in
[LIMITATIONS.md](LIMITATIONS.md)).

## The corpus

> The corpus itself, the `md_samples/` audit outputs, and the
> `download_more_excels.py` fetch script were used locally during
> development and are **not part of this repository** (large, third-party
> licensed test data doesn't belong in the package). This document is the
> record of what was run and what it found; the numbers are reproducible by
> pointing the CLI at any batch of `.xlsx` files.

1,182 real-world `.xlsx` files (54 MB), assembled 2026-07-14 from public
sources:

| Source | Files | Character |
|---|---|---|
| apache/poi `test-data/spreadsheet` (Apache-2.0) | ~350 | Bug-report attachments: merged cells, charts, pivots, encrypted, fuzzer/crash/xmlbomb files, unusual encodings |
| SpreadsheetBench `verified_400` (CC BY-SA 4.0) | 800 | Real business spreadsheets: financial models, trackers, HR data (init/golden pairs) |
| Practice-Datasets-for-Excel | 26 | Clean single-table datasets (Iris, Titanic, FIFA, NYC Airbnb, ...) |
| Original samples | ~10 | file_example_* and hand-picked POI files |

## Unit / integration suite

**85 tests, all passing** (`uv run --extra dev pytest`), ruff clean. Growth
over the project's life, each increment tied to a feature or a fixed defect:

| Milestone | Tests | Added coverage |
|---|---|---|
| Initial build (2026-07-14) | 45 | IDs, dtypes, detector isolation, merge policies, loader (mocked crypto), 5000x15 perf, batch integration |
| Limitation fixes round 1 | 52 | Occupancy cropping/offsets, min_rows knob, title-text preservation, opt-in internal-header split (incl. pinned false-positive) |
| Markdown export | 64 | Escaping, row caps, empty/multi-table rendering, `--format` integration |
| Accuracy review fixes (2026-07-15) | 77 | L-shaped fixpoint split, defined-table authority + headerRowCount=0, merged banner titles, duration/empty-string dtypes, `_errors.jsonl` collision, config validation |
| Cell-truncation fix | 80 | Megabyte-cell truncation, header truncation, unlimited mode |
| PDF-markdown feature | 85 | soffice round-trip, keep-pdf, missing-soffice error, CLI integration (auto-skip on machines without LibreOffice) |

## Full-corpus batch runs

All runs: 1,182 files in, **1,155 processed / 27 failed** -- the failure set
is identical across every run (18 fuzzer/crash/xmlbomb files, 3
password-protected, 6 genuinely corrupt/unsupported), which is the point:
hostile files are contained per-file, never crash the batch.

| Run (all 2026-07-14/15) | Output | Wall time | Tables found | Notes |
|---|---|---|---|---|
| JSONL, pre-fix baseline | 1,155 `.jsonl` | 82s | 3,652 | First full-corpus run |
| JSONL, after occupancy/calamine off-by-one fix | 1,155 `.jsonl` | 79s | 3,739 | +87 tables: sheets with data in exactly one row were silently read as empty before |
| `--format both` | 1,155 `.md` + 1,155 `.jsonl` | 86s | 3,739 | Markdown verified incl. non-ASCII sheet names |
| JSONL+MD, after accuracy-review fixes | both | 88s | 3,779 | +40 net: fixpoint splits separate merged clusters, defined header-only tables kept, banner rows shrink some ranges (211 records carry dropped-title warnings) |
| `--pdf-markdown` over full corpus | 1,152 `.pdf.md` + 1,155 `.jsonl` | 1,694s (~28 min) | 3,779 | See below |

Observed dtype distribution across the corpus (final run): string 7,871 /
empty 19,808 / int 4,960 / mixed 4,618 / float 2,301 / datetime 635 /
bool 245 / **duration 10** (the `duration` label exists because real corpus
files exercise it).

## Random 10-file quality audit (2026-07-15, seed 20260715)

Markdown was generated for 10 randomly sampled files and verified against
the real workbooks by an independent checker (raw openpyxl reads, not the
pipeline's own helpers).

| # | File | Sheets | Real cells | Tables | Coverage | Values | In MD | MD struct |
|---|---|---|---|---|---|---|---|---|
| 1 | poi_SheetTabColors | 3 | 0 | 0 | n/a | n/a | n/a | ok |
| 2 | ssb_227-40_init | 1 | 38 | 2 | 97.4% | 25/25 | 23/23 | ok |
| 3 | poi_57482-OnlyNumeric | 3 | 11 | 1 | 100% | 10/10 | 9/9 | ok |
| 4 | ssb_142-19_init | 1 | 152 | 4 | 100% | 25/25 | 25/25 | ok |
| 5 | poi_workbookProtection... | 1 | 2 | 0 | 0% | n/a | n/a | ok |
| 6 | ssb_170-13_init | 3 | 91 | 3 | 100% | 25/25 | 11/11 | ok |
| 7 | ssb_41410_golden | 1 | 47 | 2 | 100% | 25/25 | 25/25 | ok |
| 8 | ssb_262-17_golden | 2 | 170 | 2 | 98.8% | 25/25 | 25/25 | ok |
| 9 | ssb_52233_init | 1 | 24 | 2 | 91.7% | 16/16 | 16/16 | ok |
| 10 | poi_51222 | 3 | 7 | 1 | 100% | 6/6 | 6/6 | ok |

**Aggregate: 157/157 sampled cell values matched the real workbook exactly;
140/140 values verified present in the markdown; 0 malformed GFM tables.**
Every sub-100% coverage case was inspected by hand: all are lone label
cells intentionally filtered as titles, except #9's detached
`Company A | 1000` data pair -- recorded as a limitation.

## PDF-markdown full-corpus run (2026-07-15)

`--pdf-markdown` over all 1,182 files: LibreOffice PDF conversion +
LiteParse markdown, 8 parallel workers each spawning isolated soffice
instances.

- **1,152 of 1,155 extractable files got a `.pdf.md`** (30.2 MB total,
  median 0.5 KB, largest 3.7 MB).
- **3 non-fatal PDF-stage failures**, each logged with
  `"stage": "pdf_markdown", "fatal": false` while the file's extraction
  outputs were written normally -- the degradation path working exactly as
  designed:
  - `poi_duplicate-filename.xlsx` -- soffice can't load it (our extractor can)
  - `poi_xlsx-corrupted.xlsx` -- soffice crashed on it (our extractor finds 2 tables)
  - `poi_poc-shared-strings.xlsx` -- hit the 120s conversion timeout
- Concurrent soffice instances ran cleanly throughout (per-invocation
  throwaway profiles; shared profiles would deadlock).

## Defects surfaced by testing (and their outcomes)

Corpus and audit runs found real bugs that the synthetic suite alone never
would have:

| Found by | Defect | Outcome |
|---|---|---|
| Corpus run | `python_calamine` `total_height`/`total_width` off-by-one made one-row sheets read as empty | Fixed; +87 tables corpus-wide |
| Code review + repro | Non-recursive gap split merged stacked tables in L-shaped layouts | Fixed (fixpoint split) |
| Code review + repro | Defined Tables dropped when header-only; headerRowCount=0 mistook data for headers | Fixed |
| Code review + repro | Merged title banners became headers under ffill | Fixed (merge-topology check) |
| Code review + repro | timedelta dtype = "string"; empty strings poisoned dtype inference | Fixed ("duration" label; blanks excluded) |
| Code review + repro | Input named `errors.xlsx` clobbered the error log | Fixed (`_errors.jsonl` + collision guard) |
| Random audit (roll #1) | 1 MiB-per-cell file produced a **1.58 GB** markdown | Fixed (500-char cell cap -> 782 KB) |
| PDF corpus run | Same file produces a **23 GB** JSONL (lossless by design, 109 KB input) | Documented in LIMITATIONS.md, not fixed -- JSONL losslessness is intentional |
| Benchmarks | `asdict()`-based `to_dict` ~5,000x slower than needed; pandas dep cost 286 ms per worker for one call | Fixed (manual dict; pandas removed) |

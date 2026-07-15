"""Typed data structures shared across the extraction pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TableSource(str, Enum):
    DEFINED_TABLE = "defined_table"
    HEURISTIC = "heuristic"


class MergePolicy(str, Enum):
    """Policy for cells that belong to a merged range.

    FFILL: every cell in the merge (header and data body alike) takes the
    merge's top-left value. This is the default because merged cells are
    used overwhelmingly for headers/section labels, and downstream code
    expects a rectangular, fully-populated grid.
    BLANK: only the top-left cell keeps the value; the remaining cells in
    the merge are left as None (matches raw openpyxl behavior).
    """

    FFILL = "ffill"
    BLANK = "blank"


@dataclass(frozen=True)
class ExtractionConfig:
    """Tunable knobs for detection + extraction, documented in the README."""

    merge_policy: MergePolicy = MergePolicy.FFILL
    dilate_gaps: bool = True
    """Bridge a single blank row/column inside a table island before labeling."""
    min_rows: int = 2
    """Regions with fewer data+header rows than this are discarded as trivial."""
    min_cols: int = 1
    header_density_threshold: float = 0.6
    """Min fraction of string-typed cells for a row to be considered a header."""
    password: str | None = None
    """Password to try if a workbook turns out to be encrypted."""
    detect_internal_headers: bool = False
    """Opt-in: scan a heuristic region for a second header-like row appearing
    after the first (a "spike" in string-density sandwiched between rows
    that don't look header-like) and split into two tables there. This is
    how two ad-hoc tables glued together with *zero* blank row/column
    between them get separated -- the row/column-gap splitting that runs
    unconditionally can't help here since there's no gap to find. Off by
    default because the same signal (a row that's all/mostly strings) can
    also occur naturally in a genuine data body (e.g. a table where every
    row happens to be all-text), which would cause a false-positive split;
    only enable this if you've checked your data doesn't have that shape."""

    def __post_init__(self) -> None:
        if self.min_rows < 1:
            raise ValueError(f"min_rows must be >= 1, got {self.min_rows}")
        if self.min_cols < 1:
            raise ValueError(f"min_cols must be >= 1, got {self.min_cols}")
        if not 0.0 <= self.header_density_threshold <= 1.0:
            raise ValueError(
                f"header_density_threshold must be within [0, 1], got {self.header_density_threshold}"
            )


@dataclass
class TableRecord:
    id: str
    file: str
    sheet: str
    range: str
    source: TableSource
    table_name: str | None
    n_rows: int
    n_cols: int
    headers: list[str]
    dtypes: dict[str, str]
    data: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """A plain, JSON-serializable dict.

        Deliberately NOT `dataclasses.asdict(self)`: that recursively
        `copy.deepcopy`s every leaf value in `data` (which can be tens of
        thousands of cells for a large table), for no benefit here since the
        result is only ever read or serialized, never mutated back into this
        record.
        """
        return {
            "id": self.id,
            "file": self.file,
            "sheet": self.sheet,
            "range": self.range,
            "source": self.source.value,
            "table_name": self.table_name,
            "n_rows": self.n_rows,
            "n_cols": self.n_cols,
            "headers": self.headers,
            "dtypes": self.dtypes,
            "data": self.data,
            "warnings": self.warnings,
        }


class ExcelExtractionError(Exception):
    """Base class for expected, loggable extraction failures."""


class PasswordProtectedError(ExcelExtractionError):
    """The workbook is encrypted and no (working) password was supplied."""


class CorruptFileError(ExcelExtractionError):
    """The workbook could not be parsed at all."""

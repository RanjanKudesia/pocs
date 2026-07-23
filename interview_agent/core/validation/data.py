"""Data checks: does the workbook actually support what the note claims?

Pure and read-only. Each check returns counts and a sentence a category manager can
argue with, never a wall of statistics.
"""

from __future__ import annotations

from collections import Counter

from interview_agent.core.data_mapping import Value, WorkbookData
from interview_agent.core.validation import ValidationResult, failed, passed
from interview_agent.domain.evidence import Evidence

DEFAULT_EXAMPLE_LIMIT = 5

_COUNT_WORDS = {2: "two", 3: "three", 4: "four", 5: "five"}


class DataChecks:
    """Every check that reads the workbook, bound to one category's data."""

    def __init__(self, data: WorkbookData, *, example_limit: int = DEFAULT_EXAMPLE_LIMIT) -> None:
        """Hold the workbook and how many example values a result may carry."""
        self._data = data
        self._example_limit = example_limit

    @property
    def workbook(self) -> WorkbookData:
        """The data these checks read. Exposed so a node can describe what is available."""
        return self._data

    # --- the checks -------------------------------------------------------------

    def check_column_exists(self, table: str, column: str) -> ValidationResult:
        """Is there such a column at all?"""
        missing = self._missing_column(table, column)
        if missing is not None:
            return missing

        return passed(f"'{self._label(table)}' does have a '{column}' column.")

    def check_uniqueness(self, table: str, column: str) -> ValidationResult:
        """Does ``column`` hold a different value on every row?"""
        missing = self._missing_column(table, column)
        if missing is not None:
            return missing

        target = self._data.table(table)
        counts = Counter(_key(value) for value in target.values(column) if not _is_blank(value))
        repeated = [(value, count) for value, count in counts.items() if count > 1]

        if not repeated:
            return passed(
                f"Every row of '{self._label(table)}' has its own '{column}'.",
                Evidence(
                    summary=f"All {len(counts)} values are different.",
                    metrics={"distinct_values": float(len(counts)), "repeated_values": 0.0},
                ),
            )

        repeated.sort(key=lambda entry: (-entry[1], entry[0]))
        shown = repeated[: self._example_limit]

        return failed(
            self._repeats_sentence(table, column, repeated, shown),
            Evidence(
                summary=self._repeats_sentence(table, column, repeated, shown),
                metrics={
                    "distinct_values": float(len(counts)),
                    "repeated_values": float(len(repeated)),
                    "rows": float(target.row_count),
                },
                examples=tuple(value for value, _ in shown),
                omitted_example_count=max(len(repeated) - len(shown), 0),
            ),
        )

    def check_containment(
        self,
        from_table: str,
        from_column: str,
        to_table: str,
        to_column: str,
    ) -> ValidationResult:
        """What proportion of one column's values appear in another?"""
        for table, column in ((from_table, from_column), (to_table, to_column)):
            missing = self._missing_column(table, column)
            if missing is not None:
                return missing

        source = self._data.table(from_table)
        target_values = {
            _key(value)
            for value in self._data.table(to_table).values(to_column)
            if not _is_blank(value)
        }

        source_values = [
            _key(value) for value in source.values(from_column) if not _is_blank(value)
        ]
        matched_rows = sum(1 for value in source_values if value in target_values)
        distinct_missing = sorted({v for v in source_values if v not in target_values})

        match_rate = matched_rows / len(source_values) if source_values else 1.0
        shown = distinct_missing[: self._example_limit]
        evidence = Evidence(
            summary=self._containment_sentence(
                (from_table, from_column, to_table), match_rate, distinct_missing, shown
            ),
            metrics={
                "match_rate": round(match_rate, 4),
                "matched_rows": float(matched_rows),
                "unmatched_rows": float(len(source_values) - matched_rows),
                "missing_values": float(len(distinct_missing)),
            },
            examples=tuple(shown),
            omitted_example_count=max(len(distinct_missing) - len(shown), 0),
        )

        if not distinct_missing:
            return passed(evidence.summary, evidence)
        return failed(evidence.summary, evidence)

    def check_non_null(self, table: str, column: str) -> ValidationResult:
        """Is ``column`` filled in on every row?"""
        missing = self._missing_column(table, column)
        if missing is not None:
            return missing

        target = self._data.table(table)
        blanks = sum(1 for value in target.values(column) if _is_blank(value))

        evidence = Evidence(
            summary=self._blanks_sentence(table, column, blanks, target.row_count),
            metrics={
                "blank_rows": float(blanks),
                "rows": float(target.row_count),
                "filled_rows": float(target.row_count - blanks),
            },
        )

        if blanks == 0:
            return passed(evidence.summary, evidence)
        return failed(evidence.summary, evidence)

    # --- sentences the manager reads --------------------------------------------

    def _repeats_sentence(
        self,
        table: str,
        column: str,
        repeated: list[tuple[str, int]],
        shown: list[tuple[str, int]],
    ) -> str:
        listed = ", ".join(value for value, _ in shown)
        more = len(repeated) - len(shown)
        tail = f", and {more} more" if more > 0 else ""

        counts = {count for _, count in shown}
        if len(counts) == 1:
            times = _times(next(iter(counts)))
            return (
                f"{_count_word(len(repeated))} {column} "
                f"{'value appears' if len(repeated) == 1 else 'values appear'} {times} "
                f"in '{self._label(table)}': {listed}{tail}."
            )

        return (
            f"{_count_word(len(repeated))} {column} "
            f"{'value repeats' if len(repeated) == 1 else 'values repeat'} in "
            f"'{self._label(table)}': {listed}{tail}."
        )

    def _containment_sentence(
        self,
        endpoints: tuple[str, str, str],
        match_rate: float,
        missing: list[str],
        shown: list[str],
    ) -> str:
        from_table, from_column, to_table = endpoints
        if not missing:
            return (
                f"Every {from_column} in '{self._label(from_table)}' also appears in "
                f"'{self._label(to_table)}'."
            )

        listed = ", ".join(shown)
        more = len(missing) - len(shown)
        tail = f", and {more} more" if more > 0 else ""

        return (
            f"{len(missing)} {from_column} "
            f"{'value is' if len(missing) == 1 else 'values are'} used in "
            f"'{self._label(from_table)}' but missing from '{self._label(to_table)}' "
            f"({round(match_rate * 100)} in every 100 rows do match): {listed}{tail}."
        )

    def _blanks_sentence(self, table: str, column: str, blanks: int, rows: int) -> str:
        if blanks == 0:
            return f"Every row of '{self._label(table)}' has a {column}."
        return f"{blanks} of the {rows} rows in '{self._label(table)}' have no {column} filled in."

    # --- helpers ----------------------------------------------------------------

    def _label(self, table: str) -> str:
        """The table's display name. Only ever called after the table is known to exist."""
        return self._data.table(table).name

    def _missing_column(self, table: str, column: str) -> ValidationResult | None:
        if not self._data.has_table(table):
            return failed(
                f"There is no table called '{table}' in this workbook.",
            )
        if not self._data.table(table).has_column(column):
            known = ", ".join(self._data.table(table).column_names())
            return failed(
                f"'{self._label(table)}' has no '{column}' column. It has: {known}.",
            )
        return None


def _is_blank(value: Value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _key(value: Value) -> str:
    return str(value)


def _count_word(count: int) -> str:
    return _COUNT_WORDS.get(count, str(count)).capitalize() if count > 1 else "One"


def _times(count: int) -> str:
    word = _COUNT_WORDS.get(count, str(count))
    return f"on {word} rows each"

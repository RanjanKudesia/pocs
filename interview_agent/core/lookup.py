"""The lookups the agent may perform: a fixed, enumerated, read-only surface.

This is not query execution. The model picks one of six operations and supplies
arguments; it never composes anything. Every operation is bounded by a result limit
from settings, so no lookup can pour a workbook into the conversation.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from interview_agent.core.data_mapping import Table, Value, WorkbookData
from interview_agent.errors import LookupRequestError, UpstreamArtifactError

DEFAULT_MAX_RESULTS = 25
DEFAULT_SAMPLE_SEED = 20260723

_COUNT_WORDS = {1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five"}


class LookupOperation(StrEnum):
    """Every question that can be asked of the workbook. There are no others."""

    LIST_MISSING_VALUES = "list_missing_values"
    COUNT_ROWS = "count_rows"
    DISTINCT_VALUES = "distinct_values"
    COLUMN_SUMMARY = "column_summary"
    SAMPLE_ROWS = "sample_rows"
    FIND_DUPLICATES = "find_duplicates"


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """What one operation is for and what it needs. Used to check what the model sends."""

    operation: LookupOperation
    description: str
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()


OPERATIONS: dict[LookupOperation, OperationSpec] = {
    LookupOperation.LIST_MISSING_VALUES: OperationSpec(
        operation=LookupOperation.LIST_MISSING_VALUES,
        description="Which values in one column are not found in another column.",
        required=("from_table", "from_column", "to_table", "to_column"),
        optional=("limit",),
    ),
    LookupOperation.COUNT_ROWS: OperationSpec(
        operation=LookupOperation.COUNT_ROWS,
        description="How many rows a table has, optionally only those matching given values.",
        required=("table",),
        optional=("filters",),
    ),
    LookupOperation.DISTINCT_VALUES: OperationSpec(
        operation=LookupOperation.DISTINCT_VALUES,
        description="The different values that appear in one column.",
        required=("table", "column"),
        optional=("limit",),
    ),
    LookupOperation.COLUMN_SUMMARY: OperationSpec(
        operation=LookupOperation.COLUMN_SUMMARY,
        description="How full a column is, how varied, and the range it covers.",
        required=("table", "column"),
    ),
    LookupOperation.SAMPLE_ROWS: OperationSpec(
        operation=LookupOperation.SAMPLE_ROWS,
        description="A handful of example rows from a table.",
        required=("table",),
        optional=("count",),
    ),
    LookupOperation.FIND_DUPLICATES: OperationSpec(
        operation=LookupOperation.FIND_DUPLICATES,
        description="Which values appear on more than one row of a column.",
        required=("table", "column"),
        optional=("limit",),
    ),
}


class LookupResult(BaseModel, frozen=True):
    """What a lookup found: the numbers, and the sentence that goes into the chat."""

    operation: LookupOperation
    summary: str = Field(description="Plain English, ready to be said to the manager.")
    metrics: dict[str, float] = Field(default_factory=dict)
    values: tuple[str, ...] = Field(default=(), description="The values concerned, already capped.")
    rows: tuple[dict[str, Value], ...] = Field(
        default=(), description="Example rows, already capped."
    )
    omitted_count: int = Field(default=0, ge=0, description="How many more there were.")


class LookupService:
    """The six lookups, bound to one category's workbook.

    Nothing here writes. Nothing here takes a query. Adding a seventh question means
    adding a method and an entry in :data:`OPERATIONS`, deliberately.
    """

    def __init__(
        self,
        data: WorkbookData,
        *,
        max_results: int = DEFAULT_MAX_RESULTS,
        sample_seed: int = DEFAULT_SAMPLE_SEED,
    ) -> None:
        """Hold the workbook, the result cap and the seed that makes samples repeatable."""
        self._data = data
        self._max_results = max_results
        self._sample_seed = sample_seed

    # --- the single entry point the agent uses ----------------------------------

    def run(self, operation: str, arguments: Mapping[str, Any] | None = None) -> LookupResult:
        """Run one enumerated operation with the arguments it declares.

        Raises:
            LookupRequestError: if the operation is not one we offer, or the arguments
                do not match what it takes.
        """
        spec = self._spec_for(operation)
        given = dict(arguments or {})
        self._check_arguments(spec, given)

        handler: Callable[..., LookupResult] = self._handlers()[spec.operation]
        try:
            return handler(**given)
        except UpstreamArtifactError as exc:
            raise LookupRequestError(exc.message, details=exc.details) from exc

    def _handlers(self) -> dict[LookupOperation, Callable[..., LookupResult]]:
        return {
            LookupOperation.LIST_MISSING_VALUES: self.list_missing_values,
            LookupOperation.COUNT_ROWS: self.count_rows,
            LookupOperation.DISTINCT_VALUES: self.distinct_values,
            LookupOperation.COLUMN_SUMMARY: self.column_summary,
            LookupOperation.SAMPLE_ROWS: self.sample_rows,
            LookupOperation.FIND_DUPLICATES: self.find_duplicates,
        }

    # --- the operations ---------------------------------------------------------

    def list_missing_values(
        self,
        from_table: str,
        from_column: str,
        to_table: str,
        to_column: str,
        limit: int | None = None,
    ) -> LookupResult:
        """Which values used in one column never appear in another."""
        source = self._column(from_table, from_column)
        target = {_key(value) for value in self._column(to_table, to_column) if _present(value)}

        used = [_key(value) for value in source if _present(value)]
        missing = sorted({value for value in used if value not in target})
        shown, omitted = self._cap(missing, limit)

        return LookupResult(
            operation=LookupOperation.LIST_MISSING_VALUES,
            summary=self._missing_sentence(
                (from_table, from_column, to_table), missing, shown, omitted
            ),
            metrics={
                "missing_values": float(len(missing)),
                "rows_checked": float(len(used)),
                "unmatched_rows": float(sum(1 for value in used if value not in target)),
            },
            values=tuple(shown),
            omitted_count=omitted,
        )

    def count_rows(self, table: str, filters: Mapping[str, str] | None = None) -> LookupResult:
        """How many rows a table has, or how many match the given column values."""
        target = self._table(table)
        conditions = dict(filters or {})
        for column in conditions:
            self._column(table, column)

        matching = sum(1 for row in target.rows if self._matches(target, row, conditions))

        return LookupResult(
            operation=LookupOperation.COUNT_ROWS,
            summary=self._count_sentence(target, matching, conditions),
            metrics={"rows": float(matching), "rows_in_table": float(target.row_count)},
        )

    def distinct_values(self, table: str, column: str, limit: int | None = None) -> LookupResult:
        """The different values that appear in a column."""
        values = sorted({_key(value) for value in self._column(table, column) if _present(value)})
        shown, omitted = self._cap(values, limit)

        return LookupResult(
            operation=LookupOperation.DISTINCT_VALUES,
            summary=(
                f"'{self._name(table)}' has {len(values)} different "
                f"{'value' if len(values) == 1 else 'values'} for {column}"
                f"{_listing(shown, omitted)}"
            ),
            metrics={"distinct_values": float(len(values))},
            values=tuple(shown),
            omitted_count=omitted,
        )

    def column_summary(self, table: str, column: str) -> LookupResult:
        """How full a column is, how varied, and what range it covers."""
        target = self._table(table)
        values = list(self._column(table, column))
        filled = [value for value in values if _present(value)]
        distinct = {_key(value) for value in filled}
        low, high = _range_of(filled)

        metrics = {
            "rows": float(len(values)),
            "filled_rows": float(len(filled)),
            "blank_rows": float(len(values) - len(filled)),
            "distinct_values": float(len(distinct)),
        }
        if low is not None and high is not None and _all_numeric(filled):
            metrics["lowest"] = float(low)
            metrics["highest"] = float(high)

        return LookupResult(
            operation=LookupOperation.COLUMN_SUMMARY,
            summary=self._summary_sentence(target, column, values, filled, distinct, (low, high)),
            metrics=metrics,
            values=tuple(_key(value) for value in filled[:3]),
        )

    def sample_rows(self, table: str, count: int | None = None) -> LookupResult:
        """A handful of example rows, the same ones every time the question is asked."""
        target = self._table(table)
        wanted = min(self._limit(count), target.row_count)

        chooser = random.Random(f"{self._sample_seed}:{table}")  # noqa: S311 — not security
        positions = sorted(chooser.sample(range(target.row_count), wanted)) if wanted else []
        rows = tuple(target.row_as_mapping(target.rows[position]) for position in positions)

        return LookupResult(
            operation=LookupOperation.SAMPLE_ROWS,
            summary=self._sample_sentence(target, rows),
            metrics={"rows_shown": float(len(rows)), "rows_in_table": float(target.row_count)},
            rows=rows,
        )

    def find_duplicates(self, table: str, column: str, limit: int | None = None) -> LookupResult:
        """Which values appear on more than one row."""
        counts: dict[str, int] = {}
        for value in self._column(table, column):
            if _present(value):
                counts[_key(value)] = counts.get(_key(value), 0) + 1

        repeated = sorted(
            ((value, count) for value, count in counts.items() if count > 1),
            key=lambda entry: (-entry[1], entry[0]),
        )
        shown, omitted = self._cap(repeated, limit)

        return LookupResult(
            operation=LookupOperation.FIND_DUPLICATES,
            summary=self._duplicates_sentence(table, column, repeated, shown, omitted),
            metrics={
                "repeated_values": float(len(repeated)),
                "distinct_values": float(len(counts)),
            },
            values=tuple(value for value, _ in shown),
            omitted_count=omitted,
        )

    # --- sentences ---------------------------------------------------------------

    def _missing_sentence(
        self,
        endpoints: tuple[str, str, str],
        missing: list[str],
        shown: list[str],
        omitted: int,
    ) -> str:
        from_table, from_column, to_table = endpoints
        if not missing:
            return (
                f"Every {from_column} in '{self._name(from_table)}' also appears in "
                f"'{self._name(to_table)}'."
            )
        return (
            f"{len(missing)} {from_column} "
            f"{'value is' if len(missing) == 1 else 'values are'} used in "
            f"'{self._name(from_table)}' but never appear in '{self._name(to_table)}'"
            f"{_listing(shown, omitted)}"
        )

    def _count_sentence(self, table: Table, matching: int, filters: Mapping[str, str]) -> str:
        if not filters:
            return f"'{table.name}' has {matching:,} {'row' if matching == 1 else 'rows'}."

        described = " and ".join(f"{column} is {value}" for column, value in filters.items())
        return (
            f"{matching:,} of the {table.row_count:,} rows in '{table.name}' "
            f"{'has' if matching == 1 else 'have'} {described}."
        )

    def _summary_sentence(
        self,
        table: Table,
        column: str,
        values: list[Value],
        filled: list[Value],
        distinct: set[str],
        bounds: tuple[Value, Value],
    ) -> str:
        blanks = len(values) - len(filled)
        parts = [
            f"'{column}' in '{table.name}' is filled in on {len(filled):,} of {len(values):,} rows"
        ]
        if blanks:
            parts.append(f"leaving {blanks:,} blank")
        parts.append(
            f"and holds {len(distinct):,} different {'value' if len(distinct) == 1 else 'values'}"
        )

        low, high = bounds
        if low is not None and high is not None and low != high:
            parts.append(f"running from {_render_value(low)} to {_render_value(high)}")

        return ", ".join(parts) + "."

    def _sample_sentence(self, table: Table, rows: tuple[dict[str, Value], ...]) -> str:
        if not rows:
            return f"'{table.name}' has no rows to show."

        return (
            f"Here {'is' if len(rows) == 1 else 'are'} {len(rows)} "
            f"{'row' if len(rows) == 1 else 'rows'} out of {table.row_count:,} from "
            f"'{table.name}': " + "; ".join(_render_row(row) for row in rows) + "."
        )

    def _duplicates_sentence(
        self,
        table: str,
        column: str,
        repeated: list[tuple[str, int]],
        shown: list[tuple[str, int]],
        omitted: int,
    ) -> str:
        if not repeated:
            return f"Every row of '{self._name(table)}' has its own {column}."

        listed = ", ".join(f"{value} ({count} rows)" for value, count in shown)
        tail = f", and {omitted} more" if omitted else ""
        return (
            f"{_count_word(len(repeated))} {column} "
            f"{'value appears' if len(repeated) == 1 else 'values appear'} on more than "
            f"one row of '{self._name(table)}': {listed}{tail}."
        )

    # --- helpers -----------------------------------------------------------------

    def _spec_for(self, operation: str) -> OperationSpec:
        try:
            known = LookupOperation(operation)
        except ValueError as exc:
            raise LookupRequestError(
                f"'{operation}' is not something we can look up.",
                details={"offered": [member.value for member in LookupOperation]},
            ) from exc
        return OPERATIONS[known]

    def _check_arguments(self, spec: OperationSpec, given: Mapping[str, Any]) -> None:
        allowed = set(spec.required) | set(spec.optional)

        unexpected = sorted(set(given) - allowed)
        if unexpected:
            raise LookupRequestError(
                f"'{spec.operation}' does not take: {', '.join(unexpected)}.",
                details={"takes": sorted(allowed)},
            )

        absent = sorted(set(spec.required) - set(given))
        if absent:
            raise LookupRequestError(
                f"'{spec.operation}' also needs: {', '.join(absent)}.",
                details={"needs": sorted(spec.required)},
            )

    def _table(self, table: str) -> Table:
        return self._data.table(table)

    def _name(self, table: str) -> str:
        return self._data.table(table).name

    def _column(self, table: str, column: str) -> list[Value]:
        return list(self._data.table(table).values(column))

    def _limit(self, requested: int | None) -> int:
        if requested is None:
            return self._max_results
        return max(min(requested, self._max_results), 0)

    def _cap[T](self, items: Sequence[T], limit: int | None) -> tuple[list[T], int]:
        allowed = self._limit(limit)
        return list(items[:allowed]), max(len(items) - allowed, 0)

    def _matches(self, table: Table, row: Sequence[Value], filters: Mapping[str, str]) -> bool:
        named = table.row_as_mapping(row)
        return all(_key(named.get(column)) == value for column, value in filters.items())


# --- rendering ------------------------------------------------------------------


def _present(value: Value) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def _key(value: Value) -> str:
    return str(value)


def _count_word(count: int) -> str:
    return _COUNT_WORDS.get(count, f"{count:,}")


def _listing(shown: Sequence[str], omitted: int) -> str:
    if not shown:
        return "."
    tail = f", and {omitted} more" if omitted else ""
    return ": " + ", ".join(shown) + tail + "."


def _render_value(value: Value) -> str:
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return str(value)


def _render_row(row: Mapping[str, Value]) -> str:
    return ", ".join(f"{name} {_render_value(value)}" for name, value in row.items())


def _all_numeric(values: Sequence[Value]) -> bool:
    return bool(values) and all(
        isinstance(value, int | float) and not isinstance(value, bool) for value in values
    )


def _range_of(values: Sequence[Value]) -> tuple[Value, Value]:
    if not values:
        return None, None
    if _all_numeric(values):
        numbers = [value for value in values if isinstance(value, int | float)]
        return min(numbers), max(numbers)

    text = sorted(_key(value) for value in values)
    return text[0], text[-1]

"""Maps the upstream extraction output (JSON 1) into a queryable in-memory workbook.

This is the isolation layer for JSON 1's real schema: the only module that knows
the shape upstream produces. Everything downstream sees tables, columns and values.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.data_source import RawData

Value = str | int | float | bool | None
"""A single cell. Extraction flattens everything to JSON scalars."""


class _Lenient(BaseModel):
    """Upstream may add fields at any time; unknown ones are ignored, not fatal."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class _RawColumn(_Lenient):
    name: str
    dtype: str = "string"


class _RawTable(_Lenient):
    id: str
    name: str
    sheet: str = ""
    columns: tuple[_RawColumn, ...] = ()
    rows: tuple[tuple[Value, ...], ...] = ()


class _RawDataDocument(_Lenient):
    tables: tuple[_RawTable, ...] = ()


class Column(BaseModel, frozen=True):
    """One column's identity and declared type."""

    name: str
    dtype: str


class Table(BaseModel, frozen=True):
    """One extracted table: its columns, and its rows as positional values.

    Rows are stored positionally rather than as dictionaries so a workbook of a few
    thousand rows stays cheap to hold for the length of a session.
    """

    table_id: str
    name: str
    sheet: str = ""
    columns: tuple[Column, ...] = ()
    rows: tuple[tuple[Value, ...], ...] = ()

    @property
    def row_count(self) -> int:
        """How many rows this table has."""
        return len(self.rows)

    def column_names(self) -> tuple[str, ...]:
        """Every column name, in workbook order."""
        return tuple(column.name for column in self.columns)

    def has_column(self, column: str) -> bool:
        """Whether this table has a column of that name."""
        return column in self.column_names()

    def index_of(self, column: str) -> int | None:
        """The position of ``column``, or None if it is not there."""
        try:
            return self.column_names().index(column)
        except ValueError:
            return None

    def values(self, column: str) -> Iterator[Value]:
        """Every value in ``column``, in row order, including blanks.

        Raises:
            UpstreamArtifactError: if the table has no such column.
        """
        index = self.index_of(column)
        if index is None:
            raise UpstreamArtifactError(
                f"'{self.name}' has no column called '{column}'.",
                details={"table": self.table_id, "column": column},
            )
        for row in self.rows:
            yield row[index] if index < len(row) else None

    def row_as_mapping(self, row: Sequence[Value]) -> dict[str, Value]:
        """Turn one positional row into a named one, for rendering into the chat."""
        names = self.column_names()
        return {name: row[index] if index < len(row) else None for index, name in enumerate(names)}


class WorkbookData(BaseModel, frozen=True):
    """Every extracted table for one category, addressed by table id."""

    category_id: str
    tables: tuple[Table, ...] = ()

    def table(self, table_id: str) -> Table:
        """Return one table.

        Raises:
            UpstreamArtifactError: if there is no table with that id.
        """
        for table in self.tables:
            if table.table_id == table_id:
                return table

        raise UpstreamArtifactError(
            f"There is no table called '{table_id}' in this workbook.",
            details={"table": table_id, "known": [t.table_id for t in self.tables]},
        )

    def has_table(self, table_id: str) -> bool:
        """Whether a table with that id was extracted."""
        return any(table.table_id == table_id for table in self.tables)

    def table_ids(self) -> tuple[str, ...]:
        """Every table id, in workbook order."""
        return tuple(table.table_id for table in self.tables)


def build_workbook_data(category_id: str, raw: RawData) -> WorkbookData:
    """Turn the upstream extraction output into a queryable workbook.

    Raises:
        UpstreamArtifactError: if the data does not have a shape we can read.
    """
    try:
        document = _RawDataDocument.model_validate(dict(raw))
    except ValidationError as exc:
        raise UpstreamArtifactError(
            "The workbook data is not in a shape this service can read.",
            details={"errors": exc.error_count()},
        ) from exc

    return WorkbookData(
        category_id=category_id,
        tables=tuple(_map_table(table) for table in document.tables),
    )


def _map_table(raw: _RawTable) -> Table:
    width = len(raw.columns)
    rows: tuple[tuple[Any, ...], ...] = tuple(
        tuple(row[:width]) + (None,) * max(width - len(row), 0) for row in raw.rows
    )

    return Table(
        table_id=raw.id,
        name=raw.name,
        sheet=raw.sheet,
        columns=tuple(Column(name=column.name, dtype=column.dtype) for column in raw.columns),
        rows=rows,
    )

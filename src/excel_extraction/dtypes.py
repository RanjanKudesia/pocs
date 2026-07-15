"""Column dtype inference, isolated so it can be unit-tested without any
sheet/workbook machinery -- just plain Python values in, a label out."""

from __future__ import annotations

import datetime
from collections.abc import Sequence
from typing import Any

DTYPE_LABELS = frozenset({"int", "float", "bool", "datetime", "duration", "string", "mixed", "empty"})


def _label_for(value: Any) -> str:
    # bool must be checked before int: bool is a subclass of int in Python.
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return "datetime"
    if isinstance(value, datetime.timedelta):
        # Excel duration cells ([h]:mm etc.); serialized to total seconds in
        # the JSON output (see extraction._json_safe).
        return "duration"
    if isinstance(value, str):
        return "string"
    return "string"


def infer_column_dtype(values: Sequence[Any]) -> str:
    """Classify a column's values into one of DTYPE_LABELS.

    A column is only "int"/"float"/"bool"/"datetime"/"duration"/"string" if
    every non-blank value agrees; an int+float mix is reported as "float"
    (the natural numeric supertype); anything else disagreeing is "mixed".
    A column that is entirely None/empty-string is reported as "empty" --
    empty strings count as blank, consistent with how the occupancy scan and
    the header-density heuristic treat them.
    """
    labels = {_label_for(v) for v in values if v is not None and v != ""}
    if not labels:
        return "empty"
    if len(labels) == 1:
        return next(iter(labels))
    if labels == {"int", "float"}:
        return "float"
    return "mixed"

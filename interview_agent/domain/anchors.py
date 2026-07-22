"""Anchors: the addressable locations every part of the system uses to name a line."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, model_validator

from interview_agent.errors import InvalidAnchorError

SEGMENT_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
"""Segments are lowercase slugs. Anchors are typed, spoken and logged, so they stay plain."""

RELATIONSHIP_PREFIX = "rel"
OVERALL_PREFIX = "overall"
RESERVED_TARGETS = frozenset({RELATIONSHIP_PREFIX, OVERALL_PREFIX})

SEPARATOR = "."

SHORT_FORM_SEGMENTS = 2
"""``<target>.<facet>`` — a table, or the workbook overall."""

LONG_FORM_SEGMENTS = 3
"""``rel.<target>.<facet>`` — a relationship."""


class AnchorScope(StrEnum):
    """What an anchor is addressing."""

    OVERALL = "overall"
    TABLE = "table"
    RELATIONSHIP = "relationship"


_SCOPE_ORDER: dict[AnchorScope, int] = {
    AnchorScope.OVERALL: 0,
    AnchorScope.TABLE: 1,
    AnchorScope.RELATIONSHIP: 2,
}


class Anchor(BaseModel, frozen=True):
    """One addressable location in the understanding, e.g. ``weekly_sales.meaning``.

    Three string forms, one per scope:

    - overall:      ``overall.<facet>``          e.g. ``overall.purpose``
    - table:        ``<table_id>.<facet>``       e.g. ``weekly_sales.meaning``
    - relationship: ``rel.<rel_id>.<facet>``     e.g. ``rel.sales_to_products.status``

    ``rel`` and ``overall`` are reserved, so a table can never be named either.
    """

    scope: AnchorScope
    target: str
    facet: str

    @model_validator(mode="after")
    def _check_segments(self) -> Self:
        if not SEGMENT_PATTERN.match(self.facet):
            raise InvalidAnchorError(
                f"'{self.facet}' is not a valid anchor facet.",
                details={"facet": self.facet},
            )

        if self.scope is AnchorScope.OVERALL:
            if self.target != "":
                raise InvalidAnchorError(
                    "An overall anchor addresses the whole workbook and carries no target.",
                    details={"target": self.target},
                )
            return self

        if not SEGMENT_PATTERN.match(self.target):
            raise InvalidAnchorError(
                f"'{self.target}' is not a valid anchor target.",
                details={"target": self.target},
            )
        if self.scope is AnchorScope.TABLE and self.target in RESERVED_TARGETS:
            raise InvalidAnchorError(
                f"'{self.target}' is reserved and cannot name a table.",
                details={"target": self.target},
            )
        return self

    # --- construction ----------------------------------------------------------

    @classmethod
    def overall(cls, facet: str) -> Anchor:
        """Address something true of the whole workbook."""
        return cls(scope=AnchorScope.OVERALL, target="", facet=facet)

    @classmethod
    def table(cls, table_id: str, facet: str) -> Anchor:
        """Address a facet of one table."""
        return cls(scope=AnchorScope.TABLE, target=table_id, facet=facet)

    @classmethod
    def relationship(cls, relationship_id: str, facet: str) -> Anchor:
        """Address a facet of one relationship between tables."""
        return cls(scope=AnchorScope.RELATIONSHIP, target=relationship_id, facet=facet)

    @classmethod
    def parse(cls, raw: str) -> Anchor:
        """Read an anchor back from its string form.

        Raises:
            InvalidAnchorError: if ``raw`` is not a well-formed anchor.
        """
        if not isinstance(raw, str) or not raw.strip():
            raise InvalidAnchorError("An anchor cannot be empty.", details={"anchor": raw})

        text = raw.strip()
        parts = text.split(SEPARATOR)

        if len(parts) == SHORT_FORM_SEGMENTS:
            head, facet = parts
            if head == RELATIONSHIP_PREFIX:
                raise InvalidAnchorError(
                    "A relationship anchor needs a name, as in 'rel.<name>.<facet>'.",
                    details={"anchor": text},
                )
            if head == OVERALL_PREFIX:
                return cls.overall(facet)
            return cls.table(head, facet)

        if len(parts) == LONG_FORM_SEGMENTS and parts[0] == RELATIONSHIP_PREFIX:
            return cls.relationship(parts[1], parts[2])

        raise InvalidAnchorError(
            f"'{text}' is not a well-formed anchor.",
            details={"anchor": text},
        )

    # --- rendering -------------------------------------------------------------

    def __str__(self) -> str:
        """Return the canonical string form, the inverse of :meth:`parse`."""
        if self.scope is AnchorScope.OVERALL:
            return f"{OVERALL_PREFIX}{SEPARATOR}{self.facet}"
        if self.scope is AnchorScope.RELATIONSHIP:
            return f"{RELATIONSHIP_PREFIX}{SEPARATOR}{self.target}{SEPARATOR}{self.facet}"
        return f"{self.target}{SEPARATOR}{self.facet}"

    def __repr__(self) -> str:
        """Show the canonical string form in tracebacks and logs."""
        return f"Anchor({str(self)!r})"

    @property
    def sort_key(self) -> tuple[int, str, str]:
        """A total ordering, so anchor lists can be rendered deterministically."""
        return (_SCOPE_ORDER[self.scope], self.target, self.facet)

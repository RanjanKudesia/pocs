"""Port for reading the upstream relationship graph (JSON 2)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

RawGraph = Mapping[str, Any]
"""The relationship graph exactly as upstream produced it.

Deliberately opaque: its real schema belongs to another team, so nothing outside
``core.graph_mapping`` may reach into it. That one module is the isolation layer,
and the ``Any`` here is the price of not pretending to own a schema we do not.
"""


class CategorySummary(BaseModel, frozen=True):
    """A category that can be interviewed, and what it is called."""

    category_id: str
    name: str


@runtime_checkable
class GraphSourcePort(Protocol):
    """Supplies the inferred relationship graph for one product category."""

    def load(self, category_id: str) -> RawGraph:
        """Return the graph for ``category_id``.

        Raises:
            UpstreamArtifactError: if the graph is missing or unreadable.
        """
        ...

    def categories(self) -> tuple[CategorySummary, ...]:
        """Every category this source can serve, so the frontend can offer a choice."""
        ...

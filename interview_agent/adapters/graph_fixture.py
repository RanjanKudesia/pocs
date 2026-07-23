"""Adapter serving the relationship graph from the static fixture file."""

from __future__ import annotations

import json
from pathlib import Path

from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.graph_source import CategorySummary, RawGraph


class FixtureGraphSource:
    """Reads JSON 2 from a file on disk and caches it for the process.

    Stands in for the real producer. Swapping to that producer means writing a
    sibling adapter, not touching anything downstream.
    """

    def __init__(self, path: Path) -> None:
        """Bind the adapter to a fixture path; nothing is read until :meth:`load`."""
        self._path = path
        self._cache: RawGraph | None = None

    def load(self, category_id: str) -> RawGraph:
        """Return the graph, checking it is the one this fixture describes."""
        graph = self._read()
        fixture_category = str(graph.get("category", {}).get("id", ""))

        if fixture_category != category_id:
            raise UpstreamArtifactError(
                f"No relationship graph available for category '{category_id}'.",
                details={"requested": category_id, "available": fixture_category},
            )
        return graph

    def categories(self) -> tuple[CategorySummary, ...]:
        """The one category this fixture holds. A real source would list many."""
        try:
            graph = self._read()
        except UpstreamArtifactError:
            return ()

        category = graph.get("category", {})
        identifier = str(category.get("id", ""))
        return (
            (CategorySummary(category_id=identifier, name=str(category.get("name", identifier))),)
            if identifier
            else ()
        )

    def _read(self) -> RawGraph:
        if self._cache is not None:
            return self._cache

        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UpstreamArtifactError(
                "The relationship graph fixture could not be read.",
                details={"path": str(self._path)},
            ) from exc

        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UpstreamArtifactError(
                "The relationship graph fixture is not valid JSON.",
                details={"path": str(self._path), "error": exc.msg},
            ) from exc

        if not isinstance(document, dict):
            raise UpstreamArtifactError(
                "The relationship graph fixture must be a JSON object.",
                details={"path": str(self._path)},
            )

        self._cache = document
        return document

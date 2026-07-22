"""Adapter serving the extraction output from the static fixture file."""

from __future__ import annotations

import json
from pathlib import Path

from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.data_source import RawData


class FixtureDataSource:
    """Reads JSON 1 from a file on disk and caches it for the process.

    Loaded once per session and held, since every data check reads it and the
    workbook does not change during an interview.
    """

    def __init__(self, path: Path) -> None:
        """Bind the adapter to a fixture path; nothing is read until :meth:`load`."""
        self._path = path
        self._cache: RawData | None = None

    def load(self, category_id: str) -> RawData:
        """Return the extraction output, checking it is the category asked for."""
        data = self._read()
        fixture_category = str(data.get("category", {}).get("id", ""))

        if fixture_category != category_id:
            raise UpstreamArtifactError(
                f"No workbook data available for category '{category_id}'.",
                details={"requested": category_id, "available": fixture_category},
            )
        return data

    def _read(self) -> RawData:
        if self._cache is not None:
            return self._cache

        try:
            text = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UpstreamArtifactError(
                "The workbook data fixture could not be read.",
                details={"path": str(self._path)},
            ) from exc

        try:
            document = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UpstreamArtifactError(
                "The workbook data fixture is not valid JSON.",
                details={"path": str(self._path), "error": exc.msg},
            ) from exc

        if not isinstance(document, dict):
            raise UpstreamArtifactError(
                "The workbook data fixture must be a JSON object.",
                details={"path": str(self._path)},
            )

        self._cache = document
        return document

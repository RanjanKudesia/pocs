"""Port for reading the upstream extraction output (JSON 1)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

RawData = Mapping[str, Any]
"""The extraction output exactly as upstream produced it.

Deliberately opaque, for the same reason as ``RawGraph``: the schema belongs to
another team. ``core.data_mapping`` is the only module that reads inside it.
"""


@runtime_checkable
class DataSourcePort(Protocol):
    """Supplies the extracted table data for one product category."""

    def load(self, category_id: str) -> RawData:
        """Return the extraction output for ``category_id``.

        Raises:
            UpstreamArtifactError: if it is missing or unreadable.
        """
        ...

"""Port for handing the manager's corrections back to whoever produced the graph."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

PatchDocument = Mapping[str, Any]
"""A record of what a session changed, in terms of the upstream graph's own shape."""


@runtime_checkable
class GraphPatchSinkPort(Protocol):
    """Receives what one session corrected about the inferred relationship graph."""

    async def write(self, category_id: str, session_id: str, patch: PatchDocument) -> str:
        """Store ``patch`` and return an opaque location for it.

        Raises:
            AdapterError: if it could not be stored.
        """
        ...

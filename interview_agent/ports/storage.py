"""Port for durable storage of session documents and model cards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

StoredDocument = Mapping[str, Any]
"""A JSON-serialisable document. Callers own its shape; storage only moves it."""


@runtime_checkable
class StoragePort(Protocol):
    """Key-addressed document storage.

    Every adapter must behave identically under the shared contract suite — that
    test is what keeps the local and S3 implementations honest with each other.
    """

    async def save(self, key: str, document: StoredDocument) -> None:
        """Write ``document`` at ``key``, replacing anything already there.

        Raises:
            StorageError: if the write could not be completed.
        """
        ...

    async def load(self, key: str) -> StoredDocument:
        """Read the document at ``key``.

        Raises:
            StorageError: if nothing is stored at ``key``, or it cannot be read.
        """
        ...

    async def exists(self, key: str) -> bool:
        """Whether anything is stored at ``key``."""
        ...

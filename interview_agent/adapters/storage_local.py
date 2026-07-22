"""Filesystem storage adapter, used in development and by every test."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from interview_agent.errors import StorageError
from interview_agent.ports.storage import StoredDocument

SUFFIX = ".json"


class LocalStorage:
    """Stores documents as JSON files under a root directory.

    Writes go to a temporary file and are renamed into place, so a crash or a
    cancelled autosave can never leave a half-written document behind.
    """

    def __init__(self, root: Path) -> None:
        """Bind the adapter to a root directory. It is created on first write."""
        self._root = root

    async def save(self, key: str, document: StoredDocument) -> None:
        """Write ``document`` at ``key``, atomically."""
        await asyncio.to_thread(self._write, key, document)

    async def load(self, key: str) -> StoredDocument:
        """Read the document stored at ``key``."""
        return await asyncio.to_thread(self._read, key)

    async def exists(self, key: str) -> bool:
        """Whether a document is stored at ``key``."""
        return await asyncio.to_thread(self._path_for(key).is_file)

    # --- the blocking half, kept off the event loop -----------------------------

    def _write(self, key: str, document: StoredDocument) -> None:
        path = self._path_for(key)
        temporary = path.with_suffix(f"{SUFFIX}.tmp")

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")
            temporary.replace(path)
        except (OSError, TypeError, ValueError) as exc:
            temporary.unlink(missing_ok=True)
            raise StorageError(
                "The document could not be written.",
                details={"key": key},
            ) from exc

    def _read(self, key: str) -> StoredDocument:
        path = self._path_for(key)

        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise StorageError("Nothing is stored under that key.", details={"key": key}) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(
                "The stored document could not be read.",
                details={"key": key},
            ) from exc

        if not isinstance(document, dict):
            raise StorageError(
                "The stored document is not an object.",
                details={"key": key},
            )
        return document

    def _path_for(self, key: str) -> Path:
        if not key or key.startswith("/") or ".." in Path(key).parts:
            raise StorageError("That storage key is not addressable.", details={"key": key})
        return (self._root / key).with_suffix(SUFFIX)

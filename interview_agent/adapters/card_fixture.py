"""Card sink backed by ordinary storage. Used in development and by every test."""

from __future__ import annotations

from interview_agent.errors import StorageError
from interview_agent.logging import get_logger
from interview_agent.ports.card_sink import CardDocument
from interview_agent.ports.storage import StoragePort

log = get_logger(__name__)

INDEX_KEY = "cards/index"


class StorageCardSink:
    """Writes each version under its own key and keeps a small index of the latest."""

    def __init__(self, storage: StoragePort) -> None:
        """Bind the sink to the storage it writes through."""
        self._storage = storage

    async def write(self, category_id: str, version: int, card: CardDocument) -> str:
        """Store one version of a category's card and return where it went."""
        key = self._key(category_id, version)
        await self._storage.save(key, card)
        await self._remember(category_id, version)

        log.info("card.written", category_id=category_id, version=version, key=key)
        return key

    async def latest_version(self, category_id: str) -> int:
        """The highest version stored so far, or 0."""
        index = await self._index()
        return int(index.get(category_id, 0))

    async def read(self, category_id: str, version: int) -> CardDocument:
        """Read one stored version back."""
        return await self._storage.load(self._key(category_id, version))

    def _key(self, category_id: str, version: int) -> str:
        return f"cards/{category_id}/v{version}"

    async def _index(self) -> dict[str, int]:
        try:
            stored = await self._storage.load(INDEX_KEY)
        except StorageError:
            return {}
        return {str(key): int(value) for key, value in stored.items()}

    async def _remember(self, category_id: str, version: int) -> None:
        index = await self._index()
        index[category_id] = max(index.get(category_id, 0), version)
        await self._storage.save(INDEX_KEY, index)

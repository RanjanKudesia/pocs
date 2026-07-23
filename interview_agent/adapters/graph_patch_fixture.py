"""Graph patch sink backed by ordinary storage."""

from __future__ import annotations

from interview_agent.logging import get_logger
from interview_agent.ports.graph_patch_sink import PatchDocument
from interview_agent.ports.storage import StoragePort

log = get_logger(__name__)


class StorageGraphPatchSink:
    """Writes one patch per session, so corrections can be replayed upstream in order."""

    def __init__(self, storage: StoragePort) -> None:
        """Bind the sink to the storage it writes through."""
        self._storage = storage

    async def write(self, category_id: str, session_id: str, patch: PatchDocument) -> str:
        """Store the patch and return where it went."""
        key = f"patches/{category_id}/{session_id}"
        await self._storage.save(key, patch)

        log.info("graph_patch.written", category_id=category_id, session_id=session_id, key=key)
        return key

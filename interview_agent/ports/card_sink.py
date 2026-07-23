"""Port for writing the model card out to wherever downstream reads it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

CardDocument = Mapping[str, Any]
"""A model card, shaped like ``fixtures/model_card.template.json``."""


@runtime_checkable
class CardSinkPort(Protocol):
    """Receives the finished model card for one session."""

    async def write(self, category_id: str, version: int, card: CardDocument) -> str:
        """Store ``card`` and return an opaque location for it.

        Raises:
            AdapterError: if the card could not be stored.
        """
        ...

    async def latest_version(self, category_id: str) -> int:
        """The highest version already stored for a category; 0 if there are none."""
        ...

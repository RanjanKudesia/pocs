"""Engine-level errors. The engine is pure: no I/O, no store, no LLM."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OpError:
    """A problem with one operation in a patch, addressable by index."""

    index: int
    message: str


class EngineError(Exception):
    """Base class for all engine errors."""


class InvalidPatch(EngineError):
    """The patch is structurally invalid (bad ops) or failed to apply.

    Carries per-op errors so the agent (or a human) can see exactly which
    operation broke and why -- this is what the bounded self-correction loop
    feeds back to the LLM.
    """

    def __init__(self, errors: list[OpError]) -> None:
        self.errors = errors
        detail = "; ".join(f"op[{e.index}]: {e.message}" for e in errors)
        super().__init__(f"invalid patch: {detail}")


class NothingToUndo(EngineError):
    """Undo requested on a draft with an empty patch window."""


class UnknownPatchSeq(EngineError):
    """revert_to targeted a seq that is not in the current window."""


class NoOpRevert(EngineError):
    """revert_to targeted the current state; there is nothing to revert."""

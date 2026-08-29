"""Immutable state types for the patch engine.

The model card is opaque JSON throughout (see PLAN.md 4.3): the engine never
assumes anything about its structure beyond being valid JSON.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from refinement.engine.errors import OpError

# Opaque JSON. `Any` rather than a recursive alias: the engine treats cards as
# black boxes and jsonpatch is untyped anyway; a recursive alias buys noise,
# not safety, at this boundary.
Json = Any

PatchKind = Literal["change", "undo", "revert"]


@dataclass(frozen=True)
class AppliedPatch:
    """One applied patch: the append-only audit record (PLAN.md 4.4).

    Undo and revert are themselves AppliedPatches (kind "undo"/"revert") whose
    ops are the inverse of what they roll back -- the audit trail only grows.
    """

    seq: int
    kind: PatchKind
    ops: list[dict[str, Json]]
    inverse_ops: list[dict[str, Json]]
    rationale: str
    source_message_id: str | None
    created_at: datetime


@dataclass(frozen=True)
class Draft:
    """The working state of a card between checkpoints.

    Invariant: `card` == card of version `base_version` + `patches` applied in
    order. `revision` increases on every mutation (patch, undo, checkpoint)
    and backs the optimistic locking in the store (PLAN.md 4.4).
    """

    base_version: int
    card: Json
    patches: tuple[AppliedPatch, ...]
    revision: int


@dataclass(frozen=True)
class DryRunResult:
    """Outcome of applying ops to a copy. Never mutates anything."""

    ok: bool
    errors: list[OpError]
    result: Json
    diff: list[dict[str, Json]]

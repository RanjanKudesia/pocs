"""The patch engine: pure functions over Draft state.

RFC 6902 (JSON Patch) + RFC 6901 (JSON Pointer). No I/O here -- persistence
and locking live in the store layer, LLM calls in the agent layer.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import cast

import jsonpatch
import jsonpointer

from refinement.engine.errors import (
    InvalidPatch,
    NoOpRevert,
    NothingToUndo,
    OpError,
    UnknownPatchSeq,
)
from refinement.engine.model import AppliedPatch, Draft, DryRunResult, Json, PatchKind

_ALLOWED_OPS = frozenset({"add", "remove", "replace", "move", "copy", "test"})
_NEEDS_VALUE = frozenset({"add", "replace", "test"})
_NEEDS_FROM = frozenset({"move", "copy"})


def _pointer_error(path: object) -> str | None:
    """Return an error message if `path` is not a valid JSON Pointer."""
    if not isinstance(path, str):
        return f"pointer must be a string, got {type(path).__name__}"
    try:
        jsonpointer.JsonPointer(path)
    except jsonpointer.JsonPointerException as exc:
        return f"invalid JSON Pointer {path!r}: {exc}"
    return None


def validate_ops(ops: object) -> list[OpError]:
    """Structural (RFC 6902) validation of a patch, with per-op errors."""
    if not isinstance(ops, list):
        return [OpError(0, f"patch must be a list of operations, got {type(ops).__name__}")]
    if not ops:
        return [OpError(0, "patch has no operations")]

    errors: list[OpError] = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            errors.append(OpError(i, f"operation must be an object, got {type(op).__name__}"))
            continue
        name = op.get("op")
        if name not in _ALLOWED_OPS:
            errors.append(
                OpError(i, f"unknown op {name!r}; expected one of {sorted(_ALLOWED_OPS)}")
            )
            continue
        if "path" not in op:
            errors.append(OpError(i, "missing required field 'path'"))
        elif (msg := _pointer_error(op["path"])) is not None:
            errors.append(OpError(i, msg))
        if name in _NEEDS_VALUE and "value" not in op:
            errors.append(OpError(i, f"op {name!r} requires a 'value' field"))
        if name in _NEEDS_FROM:
            if "from" not in op:
                errors.append(OpError(i, f"op {name!r} requires a 'from' field"))
            elif (msg := _pointer_error(op["from"])) is not None:
                errors.append(OpError(i, msg))
    return errors


def _apply_ops(card: Json, ops: list[dict[str, Json]]) -> Json:
    """Apply ops one at a time so failures carry a precise op index."""
    doc = copy.deepcopy(card)
    for i, op in enumerate(ops):
        try:
            doc = jsonpatch.JsonPatch([op]).apply(doc)
        except (jsonpatch.JsonPatchException, jsonpointer.JsonPointerException) as exc:
            raise InvalidPatch([OpError(i, str(exc))]) from exc
    return doc


def dry_run(card: Json, ops: object) -> DryRunResult:
    """Apply ops to a copy: full result or precise per-op errors. Never mutates."""
    errors = validate_ops(ops)
    if errors:
        return DryRunResult(ok=False, errors=errors, result=None, diff=[])
    typed_ops = cast(list[dict[str, Json]], ops)
    try:
        result = _apply_ops(card, typed_ops)
    except InvalidPatch as exc:
        return DryRunResult(ok=False, errors=exc.errors, result=None, diff=[])
    return DryRunResult(ok=True, errors=[], result=result, diff=diff(card, result))


def diff(a: Json, b: Json) -> list[dict[str, Json]]:
    """RFC 6902 ops transforming `a` into `b`."""
    return cast(list[dict[str, Json]], jsonpatch.make_patch(a, b).patch)


def apply_change(
    draft: Draft,
    ops: list[dict[str, Json]],
    *,
    seq: int,
    rationale: str,
    source_message_id: str | None,
    now: datetime,
    kind: PatchKind = "change",
) -> tuple[Draft, AppliedPatch]:
    """Apply a patch to the draft; returns the new draft and the audit record.

    Raises InvalidPatch (with per-op errors) if the ops are bad -- this is the
    dry-run gate: nothing invalid ever reaches the draft.
    """
    run = dry_run(draft.card, ops)
    if not run.ok:
        raise InvalidPatch(run.errors)
    patch = AppliedPatch(
        seq=seq,
        kind=kind,
        ops=copy.deepcopy(ops),
        inverse_ops=diff(run.result, draft.card),
        rationale=rationale,
        source_message_id=source_message_id,
        created_at=now,
    )
    new_draft = Draft(
        base_version=draft.base_version,
        card=run.result,
        patches=(*draft.patches, patch),
        revision=draft.revision + 1,
    )
    return new_draft, patch


def undo_last(
    draft: Draft, *, seq: int, now: datetime, source_message_id: str | None = None
) -> tuple[Draft, AppliedPatch]:
    """Undo the most recent patch in the window (undoing an undo redoes)."""
    if not draft.patches:
        raise NothingToUndo("the current version window has no patches to undo")
    last = draft.patches[-1]
    return apply_change(
        draft,
        last.inverse_ops,
        seq=seq,
        rationale=f"undo of patch #{last.seq}",
        source_message_id=source_message_id,
        now=now,
        kind="undo",
    )


def revert_to(
    draft: Draft,
    target_seq: int,
    *,
    seq: int,
    now: datetime,
    source_message_id: str | None = None,
) -> tuple[Draft, AppliedPatch]:
    """Roll the draft back to its state just after `target_seq` was applied.

    `target_seq=0` means the window base (the last checkpoint). Recorded as a
    single 'revert' patch, so the audit trail stays append-only.
    """
    window_seqs = [p.seq for p in draft.patches]
    if target_seq != 0 and target_seq not in window_seqs:
        raise UnknownPatchSeq(
            f"seq {target_seq} is not in the current window (has {window_seqs or 'none'})"
        )
    # Rebuild the target card by unwinding inverses, newest first.
    target_card = draft.card
    for patch in reversed(draft.patches):
        if patch.seq == target_seq:
            break
        target_card = _apply_ops(target_card, patch.inverse_ops)
    ops = diff(draft.card, target_card)
    if not ops:
        raise NoOpRevert(f"draft is already at the state of seq {target_seq}")
    return apply_change(
        draft,
        ops,
        seq=seq,
        rationale=f"revert to patch #{target_seq}"
        if target_seq
        else f"revert to version v{draft.base_version} base",
        source_message_id=source_message_id,
        now=now,
        kind="revert",
    )


def checkpoint(draft: Draft, new_version: int) -> Draft:
    """Freeze the draft as `new_version`: same card, empty window, bumped revision."""
    return Draft(
        base_version=new_version,
        card=copy.deepcopy(draft.card),
        patches=(),
        revision=draft.revision + 1,
    )

"""The adapter seam (PLAN.md 4.3) and the deterministic analysis layer.

Everything structure-specific about MODEL_CARD.json lives behind CardAdapter.
Phase 1 ships OpaqueJsonAdapter: honest string-level heuristics over unknown
JSON (PLAN.md 5.1 layer 2). When the real card arrives, RealCardAdapter
replaces it -- formula parsing, a true dependency graph -- and nothing else in
the service changes.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import Protocol

from refinement.engine.model import AppliedPatch, Json


@dataclass(frozen=True)
class Issue:
    pointer: str
    message: str


class CardAdapter(Protocol):
    def validate(self, card: Json) -> list[Issue]: ...

    def dependencies(self, card: Json, pointer: str) -> list[str]:
        """Pointers elsewhere in the card that appear to reference this one."""
        ...

    def summarize(self, card: Json, *, max_chars: int = 4000) -> str: ...


def _walk(node: Json, prefix: str = "") -> list[tuple[str, Json]]:
    """(pointer, value) for every node in the document, root first."""
    out: list[tuple[str, Json]] = [(prefix or "", node)]
    if isinstance(node, dict):
        for k, v in node.items():
            token = str(k).replace("~", "~0").replace("/", "~1")
            out.extend(_walk(v, f"{prefix}/{token}"))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out.extend(_walk(v, f"{prefix}/{i}"))
    return out


def _last_token(pointer: str) -> str:
    if pointer in ("", "/"):
        return ""
    return pointer.rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")


class OpaqueJsonAdapter:
    """Structure-free heuristics: reference matching by name occurrence."""

    def validate(self, card: Json) -> list[Issue]:
        # any JSON-serializable card is structurally acceptable in phase 1
        try:
            json.dumps(card)
        except (TypeError, ValueError) as exc:
            return [Issue(pointer="", message=f"card is not valid JSON: {exc}")]
        return []

    def dependencies(self, card: Json, pointer: str) -> list[str]:
        """Where else does the changed node's *name* occur in a string value?

        Heuristic by design (PLAN.md 5.1): renaming /formulas/margin flags
        every formula string mentioning "margin". Numeric array indices have
        no name and yield nothing on their own.
        """
        name = _last_token(pointer)
        if not name or name.isdigit():
            return []
        hits: list[str] = []
        for ptr, value in _walk(card):
            if ptr == pointer or ptr.startswith(pointer + "/"):
                continue
            if isinstance(value, str) and name in value:
                hits.append(ptr)
        return hits

    def summarize(self, card: Json, *, max_chars: int = 4000) -> str:
        text = json.dumps(card, indent=1)
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "\n... (truncated)"


def search_card(card: Json, query: str) -> list[str]:
    """Pointers whose key name or string value contains `query` (case-insensitive)."""
    q = query.lower()
    hits: list[str] = []
    for ptr, value in _walk(card):
        if q in _last_token(ptr).lower() or (isinstance(value, str) and q in value.lower()):
            hits.append(ptr)
    return hits


def touched_pointers(ops: list[dict[str, Json]]) -> list[str]:
    """Every pointer a patch touches (path and, for move/copy, from)."""
    out: list[str] = []
    for op in ops:
        for key in ("path", "from"):
            if isinstance(p := op.get(key), str):
                out.append(p)
    return out


def _overlaps(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def oscillation_check(audit: list[AppliedPatch], new_ops: list[dict[str, Json]]) -> list[str]:
    """PLAN.md 5.2: does this patch re-enter territory a revert already rolled back?

    Returns human-readable warnings ("about to redo what patch #N undid"),
    empty when clean. Deterministic; the agent surfaces warnings as an MCQ
    instead of applying.
    """
    reverted_territory: dict[str, int] = {}  # pointer -> seq of the undo/revert
    undone: set[int] = set()
    for patch in audit:
        if patch.kind in ("undo", "revert"):
            for ptr in touched_pointers(patch.ops):
                reverted_territory[ptr] = patch.seq
            if patch.kind == "undo" and patch.rationale.startswith("undo of patch #"):
                with contextlib.suppress(ValueError):
                    undone.add(int(patch.rationale.removeprefix("undo of patch #")))
    warnings: list[str] = []
    for ptr in touched_pointers(new_ops):
        for reverted_ptr, seq in reverted_territory.items():
            if _overlaps(ptr, reverted_ptr):
                warnings.append(f"{ptr} was rolled back by patch #{seq} earlier in this session")
                break
    return warnings


def extract_report_items(report: Json) -> list[dict[str, Json]]:
    """Best-effort item extraction from an opaque report (PLAN.md 10.3).

    Convention-first: a dict with an "items" list of dicts -> those items,
    each given an id (its own "id" field or its index). Anything else -> the
    whole report as a single item. Firmed up when a real report sample exists.
    """
    if isinstance(report, dict) and isinstance(items := report.get("items"), list):
        out: list[dict[str, Json]] = []
        for i, item in enumerate(items):
            if isinstance(item, dict):
                out.append({"id": str(item.get("id", i)), "item": item})
            else:
                out.append({"id": str(i), "item": item})
        return out
    return [{"id": "report", "item": report}]

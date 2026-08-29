"""Phase-4 tests: the deterministic analysis layer (PLAN.md 5.1 layer 2, 5.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from refinement.adapter import (
    OpaqueJsonAdapter,
    extract_report_items,
    oscillation_check,
    search_card,
    touched_pointers,
)
from refinement.engine.model import AppliedPatch, PatchKind

NOW = datetime(2026, 8, 29, tzinfo=UTC)
ADAPTER = OpaqueJsonAdapter()

CARD: dict[str, Any] = {
    "formulas": {
        "margin": "(price - cost) / price",
        "line_total": "price * quantity",
        "profit": "margin * line_total",
    },
    "rules": [
        {"id": "healthy-margin", "condition": "margin >= 0.15"},
        {"id": "min-order", "condition": "quantity >= 10"},
    ],
}


def patch(
    seq: int, kind: PatchKind, ops: list[dict[str, Any]], rationale: str = "r"
) -> AppliedPatch:
    return AppliedPatch(
        seq=seq,
        kind=kind,
        ops=ops,
        inverse_ops=[],
        rationale=rationale,
        source_message_id=None,
        created_at=NOW,
    )


def test_dependencies_finds_name_references() -> None:
    hits = ADAPTER.dependencies(CARD, "/formulas/margin")
    assert "/formulas/profit" in hits  # "margin * line_total"
    assert "/rules/0/condition" in hits  # "margin >= 0.15"
    assert "/formulas/margin" not in hits  # never itself


def test_dependencies_numeric_index_yields_nothing() -> None:
    assert ADAPTER.dependencies(CARD, "/rules/0") == []


def test_dependencies_escaped_pointer_tokens() -> None:
    card = {"a/b": "x", "note": "the a/b field matters"}
    assert ADAPTER.dependencies(card, "/a~1b") == ["/note"]


def test_search_card_matches_keys_and_values() -> None:
    assert "/formulas/margin" in search_card(CARD, "margin")
    assert "/rules/1/condition" in search_card(CARD, "quantity >= 10")
    assert search_card(CARD, "zzz-nothing") == []


def test_validate_accepts_json_card() -> None:
    assert ADAPTER.validate(CARD) == []


def test_summarize_truncates() -> None:
    assert len(ADAPTER.summarize(CARD, max_chars=50)) <= 50 + len("\n... (truncated)")


def test_touched_pointers_includes_from() -> None:
    ops: list[dict[str, Any]] = [
        {"op": "move", "from": "/a", "path": "/b"},
        {"op": "remove", "path": "/c"},
    ]
    assert touched_pointers(ops) == ["/b", "/a", "/c"]


def test_oscillation_flags_reverted_territory() -> None:
    audit = [
        patch(1, "change", [{"op": "replace", "path": "/formulas/margin", "value": "x"}]),
        patch(
            2,
            "undo",
            [{"op": "replace", "path": "/formulas/margin", "value": "y"}],
            "undo of patch #1",
        ),
    ]
    warnings = oscillation_check(
        audit, [{"op": "replace", "path": "/formulas/margin", "value": "z"}]
    )
    assert warnings and "rolled back by patch #2" in warnings[0]


def test_oscillation_overlap_is_prefix_aware() -> None:
    audit = [patch(2, "revert", [{"op": "replace", "path": "/rules", "value": []}])]
    assert oscillation_check(audit, [{"op": "remove", "path": "/rules/0"}])
    assert not oscillation_check(audit, [{"op": "remove", "path": "/formulas/margin"}])


def test_oscillation_clean_history_is_quiet() -> None:
    audit = [patch(1, "change", [{"op": "add", "path": "/x", "value": 1}])]
    assert oscillation_check(audit, [{"op": "add", "path": "/x/y", "value": 2}]) == []


def test_extract_items_convention() -> None:
    items = extract_report_items({"items": [{"id": "f1", "msg": "bad"}, {"msg": "worse"}, "raw"]})
    assert [i["id"] for i in items] == ["f1", "1", "2"]


def test_extract_items_fallback_whole_report() -> None:
    assert extract_report_items({"weird": True}) == [{"id": "report", "item": {"weird": True}}]
    assert extract_report_items([1, 2]) == [{"id": "report", "item": [1, 2]}]

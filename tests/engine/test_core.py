"""Phase-1 tests: the patch engine (PLAN.md build order step 1)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest

from refinement.engine import (
    AppliedPatch,
    Draft,
    InvalidPatch,
    NoOpRevert,
    NothingToUndo,
    UnknownPatchSeq,
    apply_change,
    checkpoint,
    diff,
    dry_run,
    revert_to,
    undo_last,
    validate_ops,
)

NOW = datetime(2026, 8, 29, 12, 0, 0, tzinfo=UTC)


def card() -> dict[str, Any]:
    return {
        "category": "beverages",
        "formulas": {"margin": "(price - cost) / price", "line_total": "price * quantity"},
        "rules": [
            {"id": "min-order", "condition": "quantity >= 10"},
            {"id": "bulk", "condition": "quantity >= 40"},
        ],
    }


def draft(c: Any | None = None) -> Draft:
    return Draft(base_version=1, card=c if c is not None else card(), patches=(), revision=1)


class Seq:
    """Tiny per-test seq allocator, standing in for the store's counter."""

    def __init__(self) -> None:
        self.n = 0

    def __call__(self) -> int:
        self.n += 1
        return self.n


# ---------------------------------------------------------------- validate_ops


def test_validate_rejects_non_list() -> None:
    errs = validate_ops({"op": "add"})
    assert len(errs) == 1 and "must be a list" in errs[0].message


def test_validate_rejects_empty_patch() -> None:
    errs = validate_ops([])
    assert len(errs) == 1 and "no operations" in errs[0].message


def test_validate_rejects_non_dict_op() -> None:
    errs = validate_ops(["nope"])
    assert errs[0].index == 0 and "must be an object" in errs[0].message


def test_validate_rejects_unknown_op() -> None:
    errs = validate_ops([{"op": "patch", "path": "/x", "value": 1}])
    assert "unknown op 'patch'" in errs[0].message


def test_validate_requires_path() -> None:
    errs = validate_ops([{"op": "remove"}])
    assert "missing required field 'path'" in errs[0].message


def test_validate_rejects_bad_pointer() -> None:
    errs = validate_ops([{"op": "remove", "path": "rules/0"}])  # no leading slash
    assert "invalid JSON Pointer" in errs[0].message


def test_validate_rejects_non_string_path() -> None:
    errs = validate_ops([{"op": "remove", "path": 3}])
    assert "pointer must be a string" in errs[0].message


@pytest.mark.parametrize("op", ["add", "replace", "test"])
def test_validate_requires_value(op: str) -> None:
    errs = validate_ops([{"op": op, "path": "/x"}])
    assert f"op '{op}' requires a 'value'" in errs[0].message


@pytest.mark.parametrize("op", ["move", "copy"])
def test_validate_requires_from(op: str) -> None:
    errs = validate_ops([{"op": op, "path": "/x"}])
    assert f"op '{op}' requires a 'from'" in errs[0].message


def test_validate_reports_every_bad_op_with_index() -> None:
    errs = validate_ops(
        [
            {"op": "replace", "path": "/a", "value": 1},  # fine
            {"op": "remove"},  # missing path
            {"op": "explode", "path": "/b"},  # unknown op
        ]
    )
    assert [e.index for e in errs] == [1, 2]


# -------------------------------------------------------------------- dry_run


def test_dry_run_success_and_diff() -> None:
    c = card()
    run = dry_run(c, [{"op": "replace", "path": "/rules/0/condition", "value": "quantity >= 5"}])
    assert run.ok and not run.errors
    assert run.result["rules"][0]["condition"] == "quantity >= 5"
    assert run.diff == [{"op": "replace", "path": "/rules/0/condition", "value": "quantity >= 5"}]


def test_dry_run_never_mutates_input() -> None:
    c = card()
    before = copy.deepcopy(c)
    dry_run(c, [{"op": "remove", "path": "/rules/1"}])
    assert c == before


def test_dry_run_remove_missing_path_fails_with_index() -> None:
    run = dry_run(card(), [{"op": "remove", "path": "/nope"}])
    assert not run.ok and run.errors[0].index == 0


def test_dry_run_test_op_mismatch_fails() -> None:
    run = dry_run(card(), [{"op": "test", "path": "/category", "value": "snacks"}])
    assert not run.ok


def test_dry_run_reports_failing_op_index_in_sequence() -> None:
    run = dry_run(
        card(),
        [
            {"op": "add", "path": "/fields", "value": {}},  # ok
            {"op": "replace", "path": "/missing/deep", "value": 1},  # fails
        ],
    )
    assert not run.ok and run.errors[0].index == 1


def test_dry_run_move_copy_and_array_append() -> None:
    run = dry_run(
        card(),
        [
            {"op": "copy", "from": "/rules/0", "path": "/rules/-"},
            {"op": "move", "from": "/formulas/margin", "path": "/formulas/gross_margin"},
        ],
    )
    assert run.ok
    assert run.result["rules"][2]["id"] == "min-order"
    assert "margin" not in run.result["formulas"]
    assert run.result["formulas"]["gross_margin"] == "(price - cost) / price"


# ------------------------------------------------------------------ apply/undo


def test_apply_change_records_audit_and_bumps_revision() -> None:
    d = draft()
    ops = [{"op": "add", "path": "/formulas/tax", "value": "line_total * 0.18"}]
    d2, patch = apply_change(d, ops, seq=1, rationale="add GST", source_message_id="msg-1", now=NOW)
    assert d2.card["formulas"]["tax"] == "line_total * 0.18"
    assert d2.revision == 2 and d2.base_version == 1
    assert patch == AppliedPatch(
        seq=1,
        kind="change",
        ops=ops,
        inverse_ops=[{"op": "remove", "path": "/formulas/tax"}],
        rationale="add GST",
        source_message_id="msg-1",
        created_at=NOW,
    )


def test_apply_invalid_ops_raises_and_leaves_draft_untouched() -> None:
    d = draft()
    with pytest.raises(InvalidPatch) as exc:
        apply_change(
            d,
            [{"op": "remove", "path": "/nope"}],
            seq=1,
            rationale="x",
            source_message_id=None,
            now=NOW,
        )
    assert exc.value.errors[0].index == 0
    assert d.card == card() and d.revision == 1


def test_inverse_roundtrip_restores_original() -> None:
    d = draft()
    ops = [
        {"op": "replace", "path": "/rules/0/condition", "value": "quantity >= 5"},
        {"op": "remove", "path": "/rules/1"},
        {"op": "add", "path": "/formulas/tax", "value": "x"},
    ]
    d2, patch = apply_change(d, ops, seq=1, rationale="r", source_message_id=None, now=NOW)
    restored = dry_run(d2.card, patch.inverse_ops)
    assert restored.ok and restored.result == card()


def test_undo_last_restores_and_is_audited() -> None:
    d = draft()
    d2, _ = apply_change(
        d,
        [{"op": "remove", "path": "/rules/1"}],
        seq=1,
        rationale="r",
        source_message_id=None,
        now=NOW,
    )
    d3, undo = undo_last(d2, seq=2, now=NOW)
    assert d3.card == card()
    assert undo.kind == "undo" and undo.rationale == "undo of patch #1"
    assert len(d3.patches) == 2 and d3.revision == 3  # append-only: undo is a patch


def test_undo_of_undo_redoes() -> None:
    d = draft()
    d2, _ = apply_change(
        d,
        [{"op": "replace", "path": "/category", "value": "snacks"}],
        seq=1,
        rationale="r",
        source_message_id=None,
        now=NOW,
    )
    d3, _ = undo_last(d2, seq=2, now=NOW)
    d4, _ = undo_last(d3, seq=3, now=NOW)
    assert d4.card["category"] == "snacks"


def test_undo_empty_window_raises() -> None:
    with pytest.raises(NothingToUndo):
        undo_last(draft(), seq=1, now=NOW)


# -------------------------------------------------------------------- revert_to


def _three_patches() -> tuple[Draft, list[Any]]:
    seq = Seq()
    d = draft()
    states = [d.card]
    for ops in (
        [{"op": "replace", "path": "/category", "value": "snacks"}],
        [{"op": "add", "path": "/formulas/tax", "value": "t"}],
        [{"op": "remove", "path": "/rules/0"}],
    ):
        d, _ = apply_change(d, ops, seq=seq(), rationale="r", source_message_id=None, now=NOW)
        states.append(d.card)
    return d, states


def test_revert_to_mid_window_seq() -> None:
    d, states = _three_patches()
    d2, patch = revert_to(d, 1, seq=4, now=NOW)
    assert d2.card == states[1]
    assert patch.kind == "revert" and patch.rationale == "revert to patch #1"
    assert len(d2.patches) == 4  # 3 changes + 1 revert; nothing erased


def test_revert_to_zero_restores_window_base() -> None:
    d, states = _three_patches()
    d2, patch = revert_to(d, 0, seq=4, now=NOW)
    assert d2.card == states[0]
    assert "version v1 base" in patch.rationale


def test_revert_to_unknown_seq_raises() -> None:
    d, _ = _three_patches()
    with pytest.raises(UnknownPatchSeq):
        revert_to(d, 99, seq=4, now=NOW)


def test_revert_to_current_state_raises_noop() -> None:
    d, _ = _three_patches()
    with pytest.raises(NoOpRevert):
        revert_to(d, 3, seq=4, now=NOW)


# ------------------------------------------------------------------ checkpoint


def test_checkpoint_freezes_card_resets_window_bumps_revision() -> None:
    d, states = _three_patches()
    d2 = checkpoint(d, new_version=2)
    assert d2.base_version == 2 and d2.patches == () and d2.revision == d.revision + 1
    assert d2.card == states[-1]
    # frozen card is a copy: mutating the old draft's card must not leak
    d.card["category"] = "MUTATED"
    assert d2.card["category"] != "MUTATED"


# ------------------------------------------------------------------------ diff


def test_diff_between_states_applies_cleanly() -> None:
    a, b = card(), card()
    b["rules"][0]["condition"] = "quantity >= 1"
    del b["formulas"]["line_total"]
    ops = diff(a, b)
    run = dry_run(a, ops)
    assert run.ok and run.result == b


def test_diff_identical_is_empty() -> None:
    assert diff(card(), card()) == []


def test_deep_nested_and_list_ops() -> None:
    c = {"a": {"b": [{"c": [1, 2, {"d": "x"}]}]}}
    run = dry_run(
        c,
        [
            {"op": "replace", "path": "/a/b/0/c/2/d", "value": "y"},
            {"op": "add", "path": "/a/b/0/c/0", "value": 0},
        ],
    )
    assert run.ok
    assert run.result == {"a": {"b": [{"c": [0, 1, 2, {"d": "y"}]}]}}

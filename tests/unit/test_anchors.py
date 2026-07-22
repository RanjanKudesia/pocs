"""Anchors round-trip through their string form and reject anything malformed."""

from __future__ import annotations

import pytest

from interview_agent.domain.anchors import Anchor, AnchorScope
from interview_agent.errors import InvalidAnchorError

REPRESENTATIVE = [
    "overall.purpose",
    "weekly_sales.meaning",
    "product_list.meaning",
    "summary.exclusions",
    "rel.sales_to_products.status",
    "rel.promotions_to_sales.status",
    "t1.meaning",
]


@pytest.mark.parametrize("raw", REPRESENTATIVE)
def test_anchor_roundtrip(raw: str) -> None:
    anchor = Anchor.parse(raw)

    assert str(anchor) == raw
    assert Anchor.parse(str(anchor)) == anchor


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "meaning",
        "weekly_sales",
        "weekly_sales.meaning.extra",
        "rel.status",
        "rel.sales_to_products",
        "rel.sales.to.products.status",
        "Weekly_Sales.meaning",
        "weekly sales.meaning",
        "weekly_sales.MEANING",
        "9sales.meaning",
        "weekly_sales.",
        ".meaning",
        "weekly_sales..meaning",
        "overall.purpose.extra",
        "rel.rel.status.extra",
    ],
)
def test_anchor_rejects_malformed(raw: str) -> None:
    with pytest.raises(InvalidAnchorError):
        Anchor.parse(raw)


def test_anchor_parse_reads_scope_target_and_facet() -> None:
    table = Anchor.parse("weekly_sales.meaning")
    link = Anchor.parse("rel.sales_to_products.status")
    overall = Anchor.parse("overall.purpose")

    assert (table.scope, table.target, table.facet) == (
        AnchorScope.TABLE,
        "weekly_sales",
        "meaning",
    )
    assert (link.scope, link.target, link.facet) == (
        AnchorScope.RELATIONSHIP,
        "sales_to_products",
        "status",
    )
    assert (overall.scope, overall.target, overall.facet) == (AnchorScope.OVERALL, "", "purpose")


@pytest.mark.parametrize("reserved", ["rel", "overall"])
def test_anchor_rejects_reserved_word_as_table(reserved: str) -> None:
    with pytest.raises(InvalidAnchorError):
        Anchor.table(reserved, "meaning")


def test_anchor_overall_rejects_a_target() -> None:
    with pytest.raises(InvalidAnchorError):
        Anchor(scope=AnchorScope.OVERALL, target="weekly_sales", facet="purpose")


def test_anchor_is_hashable_and_compares_by_value() -> None:
    first = Anchor.table("weekly_sales", "meaning")
    second = Anchor.parse("weekly_sales.meaning")

    assert first == second
    assert len({first, second}) == 1


def test_anchor_sort_key_orders_overall_then_tables_then_relationships() -> None:
    anchors = [
        Anchor.parse("rel.sales_to_products.status"),
        Anchor.parse("weekly_sales.meaning"),
        Anchor.parse("overall.purpose"),
        Anchor.parse("product_list.meaning"),
    ]

    ordered = [str(anchor) for anchor in sorted(anchors, key=lambda a: a.sort_key)]

    assert ordered == [
        "overall.purpose",
        "product_list.meaning",
        "weekly_sales.meaning",
        "rel.sales_to_products.status",
    ]


def test_anchor_repr_shows_string_form() -> None:
    assert repr(Anchor.parse("weekly_sales.meaning")) == "Anchor('weekly_sales.meaning')"


def test_anchor_parse_tolerates_surrounding_whitespace() -> None:
    assert Anchor.parse("  weekly_sales.meaning  ") == Anchor.table("weekly_sales", "meaning")

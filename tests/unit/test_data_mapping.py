"""The JSON 1 mapper, the fixture adapter, and the defects the fixture carries on purpose."""

from __future__ import annotations

from pathlib import Path

import pytest

from interview_agent.adapters.data_fixture import FixtureDataSource
from interview_agent.core.data_mapping import WorkbookData, build_workbook_data
from interview_agent.errors import UpstreamArtifactError
from interview_agent.ports.data_source import DataSourcePort, RawData

EXPECTED_TABLES = ("weekly_sales", "summary", "product_list", "shops", "targets", "promotions")
EXPECTED_ROW_COUNTS = {
    "weekly_sales": 1100,
    "summary": 48,
    "product_list": 55,
    "shops": 42,
    "targets": 44,
    "promotions": 40,
}


# --- the adapter ----------------------------------------------------------------


def test_adapter_satisfies_the_port(data_source: FixtureDataSource) -> None:
    assert isinstance(data_source, DataSourcePort)


def test_adapter_caches_after_the_first_read(data_source: FixtureDataSource) -> None:
    assert data_source.load("beverages") is data_source.load("beverages")


def test_adapter_rejects_an_unknown_category(data_source: FixtureDataSource) -> None:
    with pytest.raises(UpstreamArtifactError, match="confectionery"):
        data_source.load("confectionery")


def test_adapter_reports_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(UpstreamArtifactError):
        FixtureDataSource(tmp_path / "absent.json").load("beverages")


def test_adapter_reports_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(UpstreamArtifactError):
        FixtureDataSource(path).load("beverages")


def test_adapter_reports_a_document_that_is_not_an_object(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    with pytest.raises(UpstreamArtifactError):
        FixtureDataSource(path).load("beverages")


# --- the mapper -----------------------------------------------------------------


def test_mapper_produces_every_table(workbook: WorkbookData) -> None:
    assert workbook.table_ids() == EXPECTED_TABLES


@pytest.mark.parametrize(("table_id", "rows"), EXPECTED_ROW_COUNTS.items())
def test_mapper_keeps_every_row(workbook: WorkbookData, table_id: str, rows: int) -> None:
    assert workbook.table(table_id).row_count == rows


def test_mapper_keeps_column_order(workbook: WorkbookData) -> None:
    assert workbook.table("weekly_sales").column_names() == (
        "week_ending",
        "shop_code",
        "product_code",
        "units_sold",
        "net_sales",
    )


def test_mapper_pads_a_short_row(raw_data: RawData) -> None:
    trimmed = dict(raw_data)
    trimmed["tables"] = [
        {**table, "rows": [row[:2] for row in table["rows"][:3]]}
        if table["id"] == "shops"
        else table
        for table in raw_data["tables"]
    ]

    workbook = build_workbook_data("beverages", trimmed)

    assert all(len(row) == 4 for row in workbook.table("shops").rows)
    assert workbook.table("shops").rows[0][3] is None


def test_mapper_rejects_data_it_cannot_read(raw_data: RawData) -> None:
    broken = dict(raw_data)
    broken["tables"] = [{"name": "no id here"}]

    with pytest.raises(UpstreamArtifactError):
        build_workbook_data("beverages", broken)


def test_mapper_ignores_unknown_upstream_fields(raw_data: RawData) -> None:
    extended = dict(raw_data)
    extended["some_new_upstream_field"] = ["anything"]

    assert build_workbook_data("beverages", extended).table_ids() == EXPECTED_TABLES


# --- querying -------------------------------------------------------------------


def test_unknown_table_raises_a_readable_error(workbook: WorkbookData) -> None:
    with pytest.raises(UpstreamArtifactError, match="no_such_table"):
        workbook.table("no_such_table")


def test_unknown_column_raises_a_readable_error(workbook: WorkbookData) -> None:
    with pytest.raises(UpstreamArtifactError, match="no_such_column"):
        list(workbook.table("shops").values("no_such_column"))


def test_row_as_mapping_names_every_value(workbook: WorkbookData) -> None:
    shops = workbook.table("shops")

    named = shops.row_as_mapping(shops.rows[0])

    assert set(named) == set(shops.column_names())
    assert str(named["shop_code"]).startswith("SH-")


def test_has_table_and_has_column(workbook: WorkbookData) -> None:
    assert workbook.has_table("shops")
    assert not workbook.has_table("ghosts")
    assert workbook.table("shops").has_column("region")
    assert not workbook.table("shops").has_column("manager")


def test_index_of_returns_none_for_an_unknown_column(workbook: WorkbookData) -> None:
    assert workbook.table("shops").index_of("manager") is None


# --- the fixture's deliberate defects -------------------------------------------


def test_fixture_has_a_genuinely_unique_column(workbook: WorkbookData) -> None:
    codes = list(workbook.table("product_list").values("product_code"))

    assert len(codes) == len(set(codes)) == 55


def test_fixture_has_three_repeated_shop_codes(workbook: WorkbookData) -> None:
    codes = list(workbook.table("shops").values("shop_code"))

    assert len(codes) == 42
    assert len(set(codes)) == 39


def test_fixture_has_47_product_codes_missing_from_the_product_list(
    workbook: WorkbookData,
) -> None:
    listed = set(workbook.table("product_list").values("product_code"))
    used = set(workbook.table("weekly_sales").values("product_code"))

    assert len(used - listed) == 47


def test_fixture_has_a_numeric_column_with_gaps(workbook: WorkbookData) -> None:
    net_sales = list(workbook.table("weekly_sales").values("net_sales"))

    assert sum(1 for value in net_sales if value is None) == 23

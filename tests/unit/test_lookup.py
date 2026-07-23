"""The lookup surface: six operations, all bounded, all read-only, all speakable."""

from __future__ import annotations

import pytest

from interview_agent.core.data_mapping import WorkbookData
from interview_agent.core.lookup import (
    OPERATIONS,
    LookupOperation,
    LookupResult,
    LookupService,
)
from interview_agent.errors import LookupRequestError

MISSING_PRODUCT_CODES = 47
DUPLICATE_SHOP_CODES = ("SH-014", "SH-032", "SH-088")

ARGUMENTS: dict[LookupOperation, dict[str, object]] = {
    LookupOperation.LIST_MISSING_VALUES: {
        "from_table": "weekly_sales",
        "from_column": "product_code",
        "to_table": "product_list",
        "to_column": "product_code",
    },
    LookupOperation.COUNT_ROWS: {"table": "weekly_sales"},
    LookupOperation.DISTINCT_VALUES: {"table": "shops", "column": "region"},
    LookupOperation.COLUMN_SUMMARY: {"table": "weekly_sales", "column": "net_sales"},
    LookupOperation.SAMPLE_ROWS: {"table": "shops", "count": 2},
    LookupOperation.FIND_DUPLICATES: {"table": "shops", "column": "shop_code"},
}


@pytest.fixture
def lookup(workbook: WorkbookData) -> LookupService:
    return LookupService(workbook)


# --- list_missing_values --------------------------------------------------------


def test_list_missing_values_returns_47(lookup: LookupService) -> None:
    result = lookup.list_missing_values(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert result.metrics["missing_values"] == MISSING_PRODUCT_CODES
    assert "47" in result.summary
    assert "Weekly Sales" in result.summary
    assert "Product List" in result.summary


def test_list_missing_values_respects_limit(lookup: LookupService) -> None:
    result = lookup.list_missing_values(
        "weekly_sales", "product_code", "product_list", "product_code", limit=3
    )

    assert len(result.values) == 3
    assert result.omitted_count == MISSING_PRODUCT_CODES - 3
    assert "and 44 more" in result.summary


def test_list_missing_values_cannot_exceed_the_configured_cap(
    workbook: WorkbookData,
) -> None:
    result = LookupService(workbook, max_results=4).list_missing_values(
        "weekly_sales", "product_code", "product_list", "product_code", limit=1000
    )

    assert len(result.values) == 4
    assert result.omitted_count == MISSING_PRODUCT_CODES - 4


def test_list_missing_values_finds_nothing_when_everything_matches(
    lookup: LookupService,
) -> None:
    result = lookup.list_missing_values("targets", "product_code", "product_list", "product_code")

    assert result.metrics["missing_values"] == 0
    assert "Every product_code" in result.summary


# --- count_rows -----------------------------------------------------------------


def test_count_rows_no_filter_returns_total(lookup: LookupService) -> None:
    result = lookup.count_rows("weekly_sales")

    assert result.metrics["rows"] == 1100
    assert "1,100 rows" in result.summary


def test_count_rows_with_filter(lookup: LookupService) -> None:
    result = lookup.count_rows("shops", filters={"shop_code": "SH-014"})

    assert result.metrics["rows"] == 2
    assert result.metrics["rows_in_table"] == 42
    assert "shop_code is SH-014" in result.summary


def test_count_rows_with_two_filters(lookup: LookupService) -> None:
    both = lookup.count_rows("shops", filters={"shop_code": "SH-014", "region": "Central"})
    mismatched = lookup.count_rows("shops", filters={"shop_code": "SH-014", "region": "North"})

    assert both.metrics["rows"] == 2
    assert " and " in both.summary
    assert mismatched.metrics["rows"] == 0


def test_count_rows_filter_that_matches_nothing(lookup: LookupService) -> None:
    result = lookup.count_rows("shops", filters={"shop_code": "SH-999"})

    assert result.metrics["rows"] == 0


def test_count_rows_rejects_an_unknown_filter_column(lookup: LookupService) -> None:
    with pytest.raises(Exception, match="manager_name"):
        lookup.count_rows("shops", filters={"manager_name": "Priya"})


# --- distinct_values ------------------------------------------------------------


def test_distinct_values_lists_the_regions(lookup: LookupService) -> None:
    result = lookup.distinct_values("shops", "region")

    assert result.metrics["distinct_values"] == 5
    assert set(result.values) == {"North", "South", "East", "West", "Central"}
    assert "5 different values for region" in result.summary


def test_distinct_values_capped_at_limit(lookup: LookupService) -> None:
    result = lookup.distinct_values("shops", "region", limit=2)

    assert len(result.values) == 2
    assert result.omitted_count == 3
    assert "and 3 more" in result.summary


# --- column_summary -------------------------------------------------------------


def test_column_summary_reports_nulls_and_range(lookup: LookupService) -> None:
    result = lookup.column_summary("weekly_sales", "net_sales")

    assert result.metrics["rows"] == 1100
    assert result.metrics["blank_rows"] == 23
    assert result.metrics["filled_rows"] == 1077
    assert result.metrics["lowest"] < result.metrics["highest"]
    assert "23 blank" in result.summary
    assert "running from" in result.summary


def test_column_summary_of_a_full_column_mentions_no_blanks(lookup: LookupService) -> None:
    result = lookup.column_summary("product_list", "product_code")

    assert result.metrics["blank_rows"] == 0
    assert "blank" not in result.summary
    assert "55 different values" in result.summary


def test_column_summary_of_text_reports_no_numeric_range(lookup: LookupService) -> None:
    result = lookup.column_summary("shops", "region")

    assert "lowest" not in result.metrics
    assert "running from Central to West" in result.summary


def test_column_summary_of_a_single_valued_column_omits_a_range(
    workbook: WorkbookData,
) -> None:
    one_value = workbook.model_copy(
        update={
            "tables": tuple(
                table.model_copy(update={"rows": (("only", "row", "here"),)})
                if table.table_id == "targets"
                else table
                for table in workbook.tables
            )
        }
    )

    result = LookupService(one_value).column_summary("targets", "region")

    assert "running from" not in result.summary


# --- sample_rows ----------------------------------------------------------------


def test_sample_rows_is_deterministic_with_seed(workbook: WorkbookData) -> None:
    first = LookupService(workbook, sample_seed=99).sample_rows("weekly_sales", count=4)
    second = LookupService(workbook, sample_seed=99).sample_rows("weekly_sales", count=4)

    assert first == second
    assert len(first.rows) == 4


def test_sample_rows_differs_with_a_different_seed(workbook: WorkbookData) -> None:
    first = LookupService(workbook, sample_seed=1).sample_rows("weekly_sales", count=4)
    second = LookupService(workbook, sample_seed=2).sample_rows("weekly_sales", count=4)

    assert first.rows != second.rows


def test_sample_rows_names_every_value(lookup: LookupService) -> None:
    result = lookup.sample_rows("shops", count=2)

    assert set(result.rows[0]) == {"shop_code", "shop_name", "region", "opened_on"}
    assert "shop_code" in result.summary


def test_sample_rows_cannot_exceed_the_cap(workbook: WorkbookData) -> None:
    result = LookupService(workbook, max_results=3).sample_rows("weekly_sales", count=500)

    assert len(result.rows) == 3


def test_sample_rows_of_an_empty_table(workbook: WorkbookData) -> None:
    emptied = workbook.model_copy(
        update={
            "tables": tuple(
                table.model_copy(update={"rows": ()}) if table.table_id == "targets" else table
                for table in workbook.tables
            )
        }
    )

    result = LookupService(emptied).sample_rows("targets")

    assert result.rows == ()
    assert "no rows to show" in result.summary


# --- find_duplicates ------------------------------------------------------------


def test_find_duplicates_returns_the_three_shop_codes(lookup: LookupService) -> None:
    result = lookup.find_duplicates("shops", "shop_code")

    assert result.values == DUPLICATE_SHOP_CODES
    assert result.metrics["repeated_values"] == 3
    assert "Three shop_code values appear" in result.summary
    for code in DUPLICATE_SHOP_CODES:
        assert code in result.summary


def test_find_duplicates_finds_none_in_a_genuine_key(lookup: LookupService) -> None:
    result = lookup.find_duplicates("product_list", "product_code")

    assert result.values == ()
    assert "has its own product_code" in result.summary


def test_find_duplicates_respects_limit(lookup: LookupService) -> None:
    result = lookup.find_duplicates("shops", "shop_code", limit=1)

    assert len(result.values) == 1
    assert result.omitted_count == 2
    assert "and 2 more" in result.summary


# --- the enumerated surface -----------------------------------------------------


@pytest.mark.parametrize("operation", list(LookupOperation))
def test_every_operation_is_reachable_through_run(
    lookup: LookupService, operation: LookupOperation
) -> None:
    result = lookup.run(operation, ARGUMENTS[operation])

    assert result.operation is operation


@pytest.mark.parametrize("operation", list(LookupOperation))
def test_all_lookups_have_plain_english_rendering(
    lookup: LookupService, operation: LookupOperation
) -> None:
    result = lookup.run(operation, ARGUMENTS[operation])

    assert result.summary.strip()
    assert result.summary.endswith(".")
    # Reads as a sentence: a capital, a quoted table name, or a leading count.
    assert result.summary[0].isupper() or result.summary[0].isdigit() or result.summary[0] == "'"


def test_every_operation_has_a_spec() -> None:
    assert set(OPERATIONS) == set(LookupOperation)
    assert all(spec.description.strip() for spec in OPERATIONS.values())


def test_run_rejects_an_operation_we_do_not_offer(lookup: LookupService) -> None:
    with pytest.raises(LookupRequestError) as excinfo:
        lookup.run("delete_everything", {"table": "shops"})

    assert "delete_everything" in str(excinfo.value)
    assert "count_rows" in str(excinfo.value.details["offered"])


def test_run_rejects_arguments_an_operation_does_not_take(lookup: LookupService) -> None:
    with pytest.raises(LookupRequestError, match="sql"):
        lookup.run("count_rows", {"table": "shops", "sql": "DROP TABLE shops"})


def test_run_reports_a_missing_argument(lookup: LookupService) -> None:
    with pytest.raises(LookupRequestError, match="column"):
        lookup.run("find_duplicates", {"table": "shops"})


def test_lookup_on_unknown_table_raises_readable_error(lookup: LookupService) -> None:
    with pytest.raises(LookupRequestError) as excinfo:
        lookup.run("count_rows", {"table": "no_such_table"})

    assert "no_such_table" in str(excinfo.value)


def test_lookup_on_unknown_column_raises_readable_error(lookup: LookupService) -> None:
    with pytest.raises(LookupRequestError, match="no_such_column"):
        lookup.run("distinct_values", {"table": "shops", "column": "no_such_column"})


# --- read-only ------------------------------------------------------------------


def test_lookup_never_mutates_source(lookup: LookupService, workbook: WorkbookData) -> None:
    before = workbook.model_copy(deep=True)

    for operation in LookupOperation:
        lookup.run(operation, ARGUMENTS[operation])

    assert workbook == before


@pytest.mark.parametrize("operation", list(LookupOperation))
def test_every_lookup_repeats_itself_exactly(
    lookup: LookupService, operation: LookupOperation
) -> None:
    first: LookupResult = lookup.run(operation, ARGUMENTS[operation])
    second: LookupResult = lookup.run(operation, ARGUMENTS[operation])

    assert first == second


def test_lookups_cope_with_a_column_that_is_entirely_blank(workbook: WorkbookData) -> None:
    """Blanks are skipped, not counted as a value, and every sentence still reads."""
    blanked = workbook.model_copy(
        update={
            "tables": tuple(
                table.model_copy(
                    update={
                        "rows": tuple(
                            (code, name, None, opened) for code, name, _, opened in table.rows
                        )
                    }
                )
                if table.table_id == "shops"
                else table
                for table in workbook.tables
            )
        }
    )
    lookup = LookupService(blanked)

    distinct = lookup.distinct_values("shops", "region")
    duplicates = lookup.find_duplicates("shops", "region")
    summary = lookup.column_summary("shops", "region")

    assert distinct.values == ()
    assert distinct.summary == "'Shops' has 0 different values for region."
    assert duplicates.values == ()
    assert summary.metrics["blank_rows"] == 42
    assert "running from" not in summary.summary

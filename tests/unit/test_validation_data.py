"""Data checks read the workbook and report what they found in plain English."""

from __future__ import annotations

from interview_agent.core.data_mapping import WorkbookData, build_workbook_data
from interview_agent.core.validation import ValidationOutcome
from interview_agent.core.validation.data import DataChecks
from interview_agent.ports.data_source import RawData

EXPECTED_MISSING_PRODUCT_CODES = 47
DUPLICATE_SHOP_CODES = ("SH-014", "SH-032", "SH-088")


# --- uniqueness -----------------------------------------------------------------


def test_uniqueness_passes_for_genuine_key(checks: DataChecks) -> None:
    result = checks.check_uniqueness("product_list", "product_code")

    assert result.passed
    assert result.evidence is not None
    assert result.evidence.metrics["repeated_values"] == 0


def test_uniqueness_fails_for_duplicated_column(checks: DataChecks) -> None:
    result = checks.check_uniqueness("shops", "shop_code")

    assert result.outcome is ValidationOutcome.FAILED_WITH_EVIDENCE
    assert result.evidence is not None
    assert result.evidence.examples == DUPLICATE_SHOP_CODES
    assert result.evidence.metrics["repeated_values"] == 3


def test_uniqueness_message_names_every_duplicate(checks: DataChecks) -> None:
    message = checks.check_uniqueness("shops", "shop_code").message

    assert "Three" in message
    for code in DUPLICATE_SHOP_CODES:
        assert code in message
    assert "two rows each" in message


# --- containment ----------------------------------------------------------------


def test_containment_full_match_returns_100_percent(checks: DataChecks) -> None:
    result = checks.check_containment("targets", "product_code", "product_list", "product_code")

    assert result.passed
    assert result.evidence is not None
    assert result.evidence.metrics["match_rate"] == 1.0
    assert result.evidence.metrics["missing_values"] == 0


def test_containment_partial_match_reports_missing_count(checks: DataChecks) -> None:
    result = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert result.outcome is ValidationOutcome.FAILED_WITH_EVIDENCE
    assert result.evidence is not None
    assert result.evidence.metrics["missing_values"] == EXPECTED_MISSING_PRODUCT_CODES
    assert str(EXPECTED_MISSING_PRODUCT_CODES) in result.message


def test_containment_evidence_caps_examples(checks: DataChecks) -> None:
    result = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert result.evidence is not None
    assert len(result.evidence.examples) == 5
    assert result.evidence.omitted_example_count == EXPECTED_MISSING_PRODUCT_CODES - 5
    assert "and 42 more" in result.message


def test_containment_respects_a_smaller_example_limit(workbook: WorkbookData) -> None:
    result = DataChecks(workbook, example_limit=2).check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert result.evidence is not None
    assert len(result.evidence.examples) == 2
    assert result.evidence.omitted_example_count == EXPECTED_MISSING_PRODUCT_CODES - 2


def test_containment_of_shop_codes_is_complete(checks: DataChecks) -> None:
    result = checks.check_containment("weekly_sales", "shop_code", "shops", "shop_code")

    assert result.passed
    assert result.evidence is not None
    assert result.evidence.metrics["match_rate"] == 1.0


def test_containment_reports_the_match_rate_as_a_proportion_of_rows(checks: DataChecks) -> None:
    result = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert result.evidence is not None
    assert result.evidence.metrics["matched_rows"] == 1053
    assert result.evidence.metrics["unmatched_rows"] == 47
    assert "96 in every 100" in result.message


# --- columns and blanks ---------------------------------------------------------


def test_check_column_exists_true_for_known_column(checks: DataChecks) -> None:
    assert checks.check_column_exists("shops", "region").passed


def test_check_column_exists_false_for_unknown_column(checks: DataChecks) -> None:
    result = checks.check_column_exists("shops", "manager_name")

    assert not result.passed
    assert "manager_name" in result.message
    assert "shop_code" in result.message


def test_non_null_reports_null_count(checks: DataChecks) -> None:
    result = checks.check_non_null("weekly_sales", "net_sales")

    assert result.outcome is ValidationOutcome.FAILED_WITH_EVIDENCE
    assert result.evidence is not None
    assert result.evidence.metrics["blank_rows"] == 23
    assert "23 of the 1100 rows" in result.message


def test_non_null_passes_for_a_fully_filled_column(checks: DataChecks) -> None:
    result = checks.check_non_null("weekly_sales", "product_code")

    assert result.passed
    assert result.evidence is not None
    assert result.evidence.metrics["blank_rows"] == 0


def test_non_null_reports_gaps_in_targets(checks: DataChecks) -> None:
    result = checks.check_non_null("targets", "target_value")

    assert not result.passed
    assert result.evidence is not None
    assert result.evidence.metrics["blank_rows"] == 4


# --- unknown tables and columns -------------------------------------------------


def test_checks_on_unknown_table_report_readably(checks: DataChecks) -> None:
    for result in (
        checks.check_uniqueness("no_such_table", "anything"),
        checks.check_non_null("no_such_table", "anything"),
        checks.check_column_exists("no_such_table", "anything"),
        checks.check_containment("no_such_table", "a", "product_list", "product_code"),
    ):
        assert not result.passed
        assert "no_such_table" in result.message


def test_containment_reports_an_unknown_target_column(checks: DataChecks) -> None:
    result = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "not_a_column"
    )

    assert not result.passed
    assert "not_a_column" in result.message


# --- purity ---------------------------------------------------------------------


def test_data_checks_are_pure(checks: DataChecks, workbook: WorkbookData) -> None:
    before = workbook.model_copy(deep=True)

    first = checks.check_containment("weekly_sales", "product_code", "product_list", "product_code")
    second = checks.check_containment(
        "weekly_sales", "product_code", "product_list", "product_code"
    )

    assert first == second
    assert workbook == before


def test_repeated_uniqueness_checks_agree(checks: DataChecks) -> None:
    assert checks.check_uniqueness("shops", "shop_code") == checks.check_uniqueness(
        "shops", "shop_code"
    )


def test_uniqueness_message_adapts_when_values_repeat_different_numbers_of_times(
    raw_data: RawData,
) -> None:
    uneven = dict(raw_data)
    uneven["tables"] = [
        {
            **table,
            "rows": [
                ["SH-001", "A", "North", "2020-01-01"],
                ["SH-001", "B", "North", "2020-01-01"],
                ["SH-001", "C", "North", "2020-01-01"],
                ["SH-002", "D", "South", "2020-01-01"],
                ["SH-002", "E", "South", "2020-01-01"],
            ],
        }
        if table["id"] == "shops"
        else table
        for table in raw_data["tables"]
    ]
    checks = DataChecks(build_workbook_data("beverages", uneven))

    message = checks.check_uniqueness("shops", "shop_code").message

    assert "Two shop_code values repeat" in message
    assert "SH-001, SH-002" in message

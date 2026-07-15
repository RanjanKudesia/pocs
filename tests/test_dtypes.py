import datetime

from excel_extraction.dtypes import infer_column_dtype


def test_all_int():
    assert infer_column_dtype([1, 2, 3]) == "int"


def test_all_float():
    assert infer_column_dtype([1.5, 2.5]) == "float"


def test_int_and_float_mix_is_float():
    assert infer_column_dtype([1, 2.5, 3]) == "float"


def test_all_bool():
    assert infer_column_dtype([True, False, True]) == "bool"


def test_bool_not_confused_with_int():
    # bool is a subclass of int in Python; must not collapse into "int".
    assert infer_column_dtype([True, 1]) == "mixed"


def test_all_string():
    assert infer_column_dtype(["a", "b", "c"]) == "string"


def test_all_datetime():
    assert infer_column_dtype([datetime.datetime(2024, 1, 1), datetime.date(2024, 1, 2)]) == "datetime"


def test_mixed_string_and_number():
    assert infer_column_dtype(["a", 1, 2]) == "mixed"


def test_nulls_are_ignored():
    assert infer_column_dtype([1, None, 2, None]) == "int"


def test_all_null_is_empty():
    assert infer_column_dtype([None, None]) == "empty"


def test_empty_sequence_is_empty():
    assert infer_column_dtype([]) == "empty"


def test_timedelta_is_duration():
    assert infer_column_dtype([datetime.timedelta(hours=2), datetime.timedelta(minutes=30)]) == "duration"


def test_timedelta_mixed_with_datetime_is_mixed():
    assert infer_column_dtype([datetime.timedelta(hours=2), datetime.datetime(2024, 1, 1)]) == "mixed"


def test_empty_strings_are_blank_not_string():
    # Consistent with the occupancy scan and header-density heuristic,
    # which both treat "" as an unoccupied cell.
    assert infer_column_dtype(["", ""]) == "empty"


def test_empty_strings_do_not_poison_numeric_column():
    assert infer_column_dtype(["", 1, 2]) == "int"

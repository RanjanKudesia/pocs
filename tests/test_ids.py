from excel_extraction.ids import generate_table_id


def test_deterministic_across_calls():
    a = generate_table_id("file.xlsx", "Sheet1", "A1:D25")
    b = generate_table_id("file.xlsx", "Sheet1", "A1:D25")
    assert a == b


def test_differs_by_filename():
    a = generate_table_id("file1.xlsx", "Sheet1", "A1:D25")
    b = generate_table_id("file2.xlsx", "Sheet1", "A1:D25")
    assert a != b


def test_differs_by_sheet():
    a = generate_table_id("file.xlsx", "Sheet1", "A1:D25")
    b = generate_table_id("file.xlsx", "Sheet2", "A1:D25")
    assert a != b


def test_differs_by_range():
    a = generate_table_id("file.xlsx", "Sheet1", "A1:D25")
    b = generate_table_id("file.xlsx", "Sheet1", "A1:D26")
    assert a != b


def test_length_configurable():
    assert len(generate_table_id("f", "s", "A1:B2", length=8)) == 8
    assert len(generate_table_id("f", "s", "A1:B2", length=32)) == 32


def test_is_hex():
    table_id = generate_table_id("f", "s", "A1:B2")
    int(table_id, 16)  # raises ValueError if not valid hex

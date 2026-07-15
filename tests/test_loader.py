from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from excel_extraction.loader import load_workbook_bytes
from excel_extraction.models import CorruptFileError, ExtractionConfig, PasswordProtectedError


def _write(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "wb.xlsx"
    path.write_bytes(content)
    return path


def test_plain_zip_passes_through_unchanged(tmp_path):
    path = _write(tmp_path, b"PK\x03\x04" + b"rest of a zip file")
    result = load_workbook_bytes(path, ExtractionConfig())
    assert result == b"PK\x03\x04" + b"rest of a zip file"


def test_garbage_bytes_raise_corrupt_file_error(tmp_path):
    path = _write(tmp_path, b"not a zip and not an ole file")
    with pytest.raises(CorruptFileError):
        load_workbook_bytes(path, ExtractionConfig())


def test_encrypted_without_password_raises_password_protected(tmp_path):
    path = _write(tmp_path, b"\xd0\xcf\x11\xe0fake ole header")
    fake_office_file = MagicMock()
    fake_office_file.is_encrypted.return_value = True
    with patch("excel_extraction.loader.msoffcrypto.OfficeFile", return_value=fake_office_file):
        with pytest.raises(PasswordProtectedError):
            load_workbook_bytes(path, ExtractionConfig(password=None))


def test_encrypted_with_wrong_password_raises_password_protected(tmp_path):
    path = _write(tmp_path, b"\xd0\xcf\x11\xe0fake ole header")
    fake_office_file = MagicMock()
    fake_office_file.is_encrypted.return_value = True
    fake_office_file.load_key.side_effect = Exception("bad password")
    with patch("excel_extraction.loader.msoffcrypto.OfficeFile", return_value=fake_office_file):
        with pytest.raises(PasswordProtectedError):
            load_workbook_bytes(path, ExtractionConfig(password="wrong"))


def test_encrypted_with_correct_password_decrypts(tmp_path):
    path = _write(tmp_path, b"\xd0\xcf\x11\xe0fake ole header")
    fake_office_file = MagicMock()
    fake_office_file.is_encrypted.return_value = True

    def fake_decrypt(buf):
        buf.write(b"PK\x03\x04decrypted contents")

    fake_office_file.decrypt.side_effect = fake_decrypt
    with patch("excel_extraction.loader.msoffcrypto.OfficeFile", return_value=fake_office_file):
        result = load_workbook_bytes(path, ExtractionConfig(password="correct"))
    assert result == b"PK\x03\x04decrypted contents"

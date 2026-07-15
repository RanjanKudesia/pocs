"""Turn a path on disk into workbook bytes, transparently handling
password-protected files via msoffcrypto-tool. Kept separate from
extraction.py so the decrypt-or-fail branch is easy to unit test."""

from __future__ import annotations

import io
from pathlib import Path

import msoffcrypto

from .models import CorruptFileError, ExtractionConfig, PasswordProtectedError

ZIP_MAGIC = b"PK\x03\x04"


def load_workbook_bytes(path: Path, config: ExtractionConfig) -> bytes:
    """Return the raw (decrypted, if necessary) bytes of an xlsx file.

    Raises:
        CorruptFileError: file isn't readable as zip-based xlsx or OLE/CFB.
        PasswordProtectedError: file is encrypted and decryption failed or
            no password was configured.
    """
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CorruptFileError(f"Could not read {path}: {exc}") from exc

    if raw[:4] == ZIP_MAGIC:
        return raw

    try:
        office_file = msoffcrypto.OfficeFile(io.BytesIO(raw))
        is_encrypted = office_file.is_encrypted()
    except Exception as exc:
        raise CorruptFileError(
            f"{path.name} is not a valid xlsx (not a zip, and not a recognized OLE container): {exc}"
        ) from exc

    if not is_encrypted:
        raise CorruptFileError(f"{path.name} is not a valid zip-based xlsx and is not encrypted")

    if not config.password:
        raise PasswordProtectedError(f"{path.name} is password-protected; no password was supplied")

    decrypted = io.BytesIO()
    try:
        office_file.load_key(password=config.password)
        office_file.decrypt(decrypted)
    except Exception as exc:
        raise PasswordProtectedError(f"{path.name}: decryption failed with the supplied password: {exc}") from exc

    return decrypted.getvalue()

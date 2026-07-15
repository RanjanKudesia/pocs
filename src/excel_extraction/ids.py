"""Deterministic table IDs.

IDs must be reproducible across re-runs of the same file so downstream
diffing/re-processing can match records up by ID rather than by position.
We deliberately use a content hash instead of a random UUID.
"""

from __future__ import annotations

import hashlib

ID_LENGTH = 16


def generate_table_id(filename: str, sheet_name: str, cell_range: str, length: int = ID_LENGTH) -> str:
    """sha256("filename|sheet_name|cell_range"), truncated to `length` hex chars.

    `filename` should be a stable identifier (e.g. the file's basename, or a
    path relative to the batch's input root) -- do not pass an absolute path
    that varies between machines/runs if you need cross-machine reproducibility.
    """
    key = f"{filename}|{sheet_name}|{cell_range}".encode()
    return hashlib.sha256(key).hexdigest()[:length]

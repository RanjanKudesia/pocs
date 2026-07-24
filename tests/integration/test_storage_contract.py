"""The contract every storage adapter must satisfy, plus the filesystem one's own edges.

The parametrised suite runs against the local adapter, S3 under moto, and the in-memory
fake. It is the test that keeps the port honest: an adapter that behaves differently
from the others fails here rather than in production.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from interview_agent.adapters.storage_local import LocalStorage
from interview_agent.adapters.storage_s3 import S3Storage
from interview_agent.errors import StorageError
from interview_agent.ports.storage import StoragePort
from tests.fakes.fake_storage import FakeStorage

CONTRACT_BUCKET = "contract-suite"

DOCUMENT: dict[str, Any] = {
    "session": {"session_id": "sess-1"},
    "changes": [{"seq": 1, "anchors": ["weekly_sales.meaning"]}],
}


@pytest.fixture(params=["local", "s3", "fake"])
def adapter(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StoragePort]:
    """The contract suite runs against every adapter, so none can drift.

    This is the test that keeps the abstraction honest: the local adapter, the S3
    adapter under moto, and the fake all have to behave identically.
    """
    if request.param == "local":
        yield LocalStorage(tmp_path / "store")
        return
    if request.param == "fake":
        yield FakeStorage()
        return

    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")

    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-1")
        client.create_bucket(
            Bucket=CONTRACT_BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "eu-west-1"},
        )
        yield S3Storage(CONTRACT_BUCKET, client=client, backoff_s=0.0)


# --- the shared contract --------------------------------------------------------


def test_adapter_satisfies_the_port(adapter: StoragePort) -> None:
    assert isinstance(adapter, StoragePort)


async def test_storage_port_contract_save_then_load(adapter: StoragePort) -> None:
    await adapter.save("sessions/sess-1", DOCUMENT)

    assert await adapter.load("sessions/sess-1") == DOCUMENT


async def test_storage_port_contract_exists(adapter: StoragePort) -> None:
    assert await adapter.exists("sessions/sess-1") is False

    await adapter.save("sessions/sess-1", DOCUMENT)

    assert await adapter.exists("sessions/sess-1") is True


async def test_storage_port_contract_save_replaces(adapter: StoragePort) -> None:
    await adapter.save("sessions/sess-1", DOCUMENT)

    await adapter.save("sessions/sess-1", {"session": {"session_id": "sess-1"}, "changes": []})

    assert await adapter.load("sessions/sess-1") == {
        "session": {"session_id": "sess-1"},
        "changes": [],
    }


async def test_storage_port_contract_load_missing_raises(adapter: StoragePort) -> None:
    with pytest.raises(StorageError):
        await adapter.load("sessions/never-written")


async def test_storage_port_contract_keys_are_independent(adapter: StoragePort) -> None:
    await adapter.save("sessions/a", {"which": "a"})
    await adapter.save("sessions/b", {"which": "b"})

    assert await adapter.load("sessions/a") == {"which": "a"}
    assert await adapter.load("sessions/b") == {"which": "b"}


async def test_storage_port_contract_stored_document_is_a_copy(adapter: StoragePort) -> None:
    mutable: dict[str, Any] = {"notes": ["first"]}
    await adapter.save("sessions/sess-1", mutable)

    mutable["notes"].append("second")

    stored = await adapter.load("sessions/sess-1")
    assert stored["notes"] == ["first"]


# --- specific to the filesystem adapter -----------------------------------------


async def test_local_storage_creates_its_root_on_first_write(tmp_path: Path) -> None:
    root = tmp_path / "not-yet-there"
    storage = LocalStorage(root)

    await storage.save("sessions/sess-1", DOCUMENT)

    assert (root / "sessions" / "sess-1.json").is_file()


async def test_local_storage_leaves_no_temporary_file_behind(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)

    await storage.save("sessions/sess-1", DOCUMENT)

    leftovers = await asyncio.to_thread(lambda: list(tmp_path.rglob("*.tmp")))
    assert leftovers == []


async def test_local_storage_rejects_a_key_that_escapes_the_root(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)

    with pytest.raises(StorageError):
        await storage.save("../outside", DOCUMENT)


@pytest.mark.parametrize("key", ["", "/absolute"])
async def test_local_storage_rejects_an_unaddressable_key(tmp_path: Path, key: str) -> None:
    storage = LocalStorage(tmp_path)

    with pytest.raises(StorageError):
        await storage.exists(key)


async def test_local_storage_rejects_a_document_it_cannot_serialise(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path)

    with pytest.raises(StorageError):
        await storage.save("sessions/sess-1", {"when": object()})


async def test_local_storage_rejects_a_file_that_is_not_json(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "sess-1.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(StorageError):
        await LocalStorage(tmp_path).load("sessions/sess-1")


async def test_local_storage_rejects_a_document_that_is_not_an_object(tmp_path: Path) -> None:
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "sess-1.json").write_text("[1, 2, 3]", encoding="utf-8")

    with pytest.raises(StorageError):
        await LocalStorage(tmp_path).load("sessions/sess-1")

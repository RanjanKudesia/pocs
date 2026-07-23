"""The S3 adapter, against moto. No test in this suite reaches real AWS."""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from interview_agent.adapters.storage_s3 import S3Storage
from interview_agent.errors import StorageError
from interview_agent.ports.storage import StoragePort

BUCKET = "interview-agent-test"
DOCUMENT: dict[str, Any] = {"session": {"session_id": "sess-1"}, "changes": []}


@pytest.fixture
def s3_storage(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A bucket that only exists inside moto, with versioning on as production has."""
    for name, value in (
        ("AWS_ACCESS_KEY_ID", "testing"),
        ("AWS_SECRET_ACCESS_KEY", "testing"),
        ("AWS_SECURITY_TOKEN", "testing"),
        ("AWS_SESSION_TOKEN", "testing"),
        ("AWS_DEFAULT_REGION", "eu-west-1"),
    ):
        monkeypatch.setenv(name, value)

    with mock_aws():
        client = boto3.client("s3", region_name="eu-west-1")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "eu-west-1"}
        )
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield S3Storage(BUCKET, client=client, backoff_s=0.0)


def test_adapter_satisfies_the_port(s3_storage: S3Storage) -> None:
    assert isinstance(s3_storage, StoragePort)


async def test_s3_adapter_writes_and_reads(s3_storage: S3Storage) -> None:
    await s3_storage.save("sessions/sess-1", DOCUMENT)

    assert await s3_storage.load("sessions/sess-1") == DOCUMENT


async def test_s3_adapter_reports_a_missing_key(s3_storage: S3Storage) -> None:
    with pytest.raises(StorageError) as excinfo:
        await s3_storage.load("sessions/never-written")

    assert excinfo.value.details["missing"] is True


async def test_s3_adapter_exists(s3_storage: S3Storage) -> None:
    assert await s3_storage.exists("sessions/sess-1") is False

    await s3_storage.save("sessions/sess-1", DOCUMENT)

    assert await s3_storage.exists("sessions/sess-1") is True


async def test_s3_adapter_keeps_a_prefix_out_of_the_key(s3_storage: S3Storage) -> None:
    prefixed = S3Storage(BUCKET, prefix="interviews/", client=s3_storage._client)

    await prefixed.save("sessions/sess-1", DOCUMENT)

    assert await prefixed.load("sessions/sess-1") == DOCUMENT
    assert await s3_storage.exists("interviews/sessions/sess-1") is True


async def test_s3_adapter_rejects_a_key_that_escapes_the_prefix(s3_storage: S3Storage) -> None:
    with pytest.raises(StorageError):
        await s3_storage.save("../outside", DOCUMENT)


async def test_s3_adapter_retries_transient_error(s3_storage: S3Storage) -> None:
    """A throttle is worth another go; the caller never sees it."""
    real = s3_storage._client.put_object
    attempts: list[int] = []

    def flaky(**kwargs: Any) -> Any:
        attempts.append(1)
        if len(attempts) == 1:
            raise ClientError({"Error": {"Code": "SlowDown", "Message": "slow down"}}, "PutObject")
        return real(**kwargs)

    s3_storage._client.put_object = flaky  # type: ignore[method-assign]

    await s3_storage.save("sessions/sess-1", DOCUMENT)

    assert len(attempts) == 2
    assert await s3_storage.load("sessions/sess-1") == DOCUMENT


async def test_s3_adapter_gives_up_after_the_limit(s3_storage: S3Storage) -> None:
    def always_throttled(**_: Any) -> Any:
        raise ClientError({"Error": {"Code": "SlowDown", "Message": "slow down"}}, "PutObject")

    s3_storage._client.put_object = always_throttled  # type: ignore[method-assign]

    with pytest.raises(StorageError, match="3 attempts"):
        await s3_storage.save("sessions/sess-1", DOCUMENT)


async def test_s3_adapter_does_not_retry_a_permissions_problem(s3_storage: S3Storage) -> None:
    attempts: list[int] = []

    def denied(**_: Any) -> Any:
        attempts.append(1)
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutObject")

    s3_storage._client.put_object = denied  # type: ignore[method-assign]

    with pytest.raises(StorageError) as excinfo:
        await s3_storage.save("sessions/sess-1", DOCUMENT)

    assert len(attempts) == 1, "retrying a permissions problem only wastes the hour"
    assert excinfo.value.details["code"] == "AccessDenied"


async def test_s3_adapter_rejects_a_stored_document_that_is_not_an_object(
    s3_storage: S3Storage,
) -> None:
    s3_storage._client.put_object(Bucket=BUCKET, Key="sessions/sess-1.json", Body=b"[1, 2, 3]")

    with pytest.raises(StorageError):
        await s3_storage.load("sessions/sess-1")


async def test_s3_adapter_rejects_a_stored_document_that_is_not_json(
    s3_storage: S3Storage,
) -> None:
    s3_storage._client.put_object(Bucket=BUCKET, Key="sessions/sess-1.json", Body=b"{not json")

    with pytest.raises(StorageError):
        await s3_storage.load("sessions/sess-1")


async def test_versioning_keeps_the_earlier_write(s3_storage: S3Storage) -> None:
    """Production buckets have versioning on, so a save never destroys history."""
    await s3_storage.save("sessions/sess-1", {"take": 1})
    await s3_storage.save("sessions/sess-1", {"take": 2})

    versions = s3_storage._client.list_object_versions(Bucket=BUCKET, Prefix="sessions/sess-1.json")

    assert len(versions["Versions"]) == 2
    assert await s3_storage.load("sessions/sess-1") == {"take": 2}


async def test_a_connection_failure_is_retried_then_reported(s3_storage: S3Storage) -> None:
    """A network problem is not a ClientError, and is still worth another go."""
    attempts: list[int] = []

    def unreachable(**_: Any) -> Any:
        attempts.append(1)
        raise EndpointConnectionError(endpoint_url="https://s3.eu-west-1.amazonaws.com")

    s3_storage._client.put_object = unreachable  # type: ignore[method-assign]

    with pytest.raises(StorageError, match="3 attempts"):
        await s3_storage.save("sessions/sess-1", DOCUMENT)

    assert len(attempts) == 3


async def test_exists_reports_a_real_failure_rather_than_saying_no(
    s3_storage: S3Storage,
) -> None:
    """A permissions problem is not the same as an absent object, and must not look like one."""

    def denied(**_: Any) -> Any:
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "HeadObject")

    s3_storage._client.head_object = denied  # type: ignore[method-assign]

    with pytest.raises(StorageError):
        await s3_storage.exists("sessions/sess-1")

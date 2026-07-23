"""S3 storage adapter. Bucket versioning is assumed, so writes never lose history.

The blocking boto3 calls run off the event loop. Transient failures — throttling and
the 5xx family — are retried a bounded number of times; anything else is reported
straight away, since retrying a permissions problem only wastes the manager's hour.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from interview_agent.errors import StorageError
from interview_agent.logging import get_logger
from interview_agent.ports.storage import StoredDocument

if TYPE_CHECKING:  # pragma: no cover — typing only
    from mypy_boto3_s3.client import S3Client

log = get_logger(__name__)

SUFFIX = ".json"
DEFAULT_ATTEMPTS = 3
DEFAULT_BACKOFF_S = 0.2

TRANSIENT_CODES = frozenset(
    {
        "InternalError",
        "RequestTimeout",
        "RequestTimeTooSkewed",
        "ServiceUnavailable",
        "SlowDown",
        "ThrottlingException",
        "503",
        "500",
    }
)
NOT_FOUND_CODES = frozenset({"NoSuchKey", "404", "NoSuchBucket"})


class S3Storage:
    """Stores documents as JSON objects under a prefix in one bucket."""

    def __init__(
        self,
        bucket: str,
        *,
        prefix: str = "",
        client: S3Client | None = None,
        max_attempts: int = DEFAULT_ATTEMPTS,
        backoff_s: float = DEFAULT_BACKOFF_S,
    ) -> None:
        """Bind the adapter to a bucket. A client may be injected for tests."""
        self._bucket = bucket
        self._prefix = prefix.strip("/")
        self._client = client or boto3.client("s3")
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s

    async def save(self, key: str, document: StoredDocument) -> None:
        """Write ``document`` at ``key``."""
        body = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")

        await self._attempt(
            "save",
            key,
            lambda: self._client.put_object(
                Bucket=self._bucket,
                Key=self._object_key(key),
                Body=body,
                ContentType="application/json",
            ),
        )

    async def load(self, key: str) -> StoredDocument:
        """Read the document stored at ``key``."""
        response = await self._attempt(
            "load",
            key,
            lambda: self._client.get_object(Bucket=self._bucket, Key=self._object_key(key)),
        )

        try:
            document = json.loads(response["Body"].read().decode("utf-8"))
        except (ValueError, KeyError, AttributeError) as exc:
            raise StorageError(
                "The stored document could not be read.", details={"key": key}
            ) from exc

        if not isinstance(document, dict):
            raise StorageError("The stored document is not an object.", details={"key": key})
        return document

    async def exists(self, key: str) -> bool:
        """Whether anything is stored at ``key``."""
        try:
            await self._attempt(
                "exists",
                key,
                lambda: self._client.head_object(Bucket=self._bucket, Key=self._object_key(key)),
            )
        except StorageError as exc:
            if exc.details.get("missing"):
                return False
            raise
        return True

    # --- internals ----------------------------------------------------------------

    def _object_key(self, key: str) -> str:
        if not key or key.startswith("/") or ".." in PurePosixPath(key).parts:
            raise StorageError("That storage key is not addressable.", details={"key": key})

        path = f"{key}{SUFFIX}"
        return f"{self._prefix}/{path}" if self._prefix else path

    async def _attempt(self, what: str, key: str, call: Any) -> Any:
        self._object_key(key)  # refuse an unaddressable key before any network call
        last: Exception | None = None

        for attempt in range(1, self._max_attempts + 1):
            try:
                return await asyncio.to_thread(call)
            except ClientError as exc:
                code = _code_of(exc)
                if code in NOT_FOUND_CODES:
                    raise StorageError(
                        "Nothing is stored under that key.",
                        details={"key": key, "missing": True},
                    ) from exc
                if code not in TRANSIENT_CODES:
                    raise StorageError(
                        f"The document could not be {what}d.",
                        details={"key": key, "code": code},
                    ) from exc
                last = exc
            except BotoCoreError as exc:
                last = exc

            if attempt < self._max_attempts:
                log.warning("s3.retrying", operation=what, key=key, attempt=attempt)
                await asyncio.sleep(self._backoff_s * attempt)

        raise StorageError(
            f"The document could not be {what}d after {self._max_attempts} attempts.",
            details={"key": key},
        ) from last


def _code_of(error: ClientError) -> str:
    response = getattr(error, "response", {}) or {}
    return str(response.get("Error", {}).get("Code", ""))

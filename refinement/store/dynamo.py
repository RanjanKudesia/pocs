"""DynamoDB session store (PLAN.md 7.3).

Single-table layout:

    PK = SESSION#{id}
    SK = META | DRAFT | DATA | AGENT | VERSION#{n} | PATCH#{seq} | REPORT#{n}
         | MSG#{seq} | IDEMP#...

Design notes:
- JSON blobs (card, data, reports, ops) are stored as json.dumps strings --
  no Decimal round-tripping. The 400 KB item cap is a known open flag; the API
  layer enforces a configurable size limit below it.
- The draft's window patches are embedded in the DRAFT item (bounded: a window
  lasts one checkpoint cycle). PATCH# items are the global append-only audit.
- Every draft mutation is a TransactWriteItems conditional on META's
  draft_revision -- optimistic locking (PLAN.md 4.4). boto3 is sync; calls are
  wrapped in asyncio.to_thread.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from refinement.engine.model import AppliedPatch, Draft, Json
from refinement.store.base import (
    CardRef,
    ReportNotFound,
    RevisionConflict,
    SessionAlreadyExists,
    SessionMeta,
    SessionNotFound,
    VersionInfo,
    VersionNotFound,
)
from refinement.store.serde import patch_from_dict, patch_to_dict

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.client import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import (
        AttributeValueTypeDef,
        TransactWriteItemTypeDef,
    )

_Item = dict[str, "AttributeValueTypeDef"]


def create_table(client: DynamoDBClient, table_name: str) -> None:
    """Create the single table (dev / DynamoDB Local / tests)."""
    client.create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    client.get_waiter("table_exists").wait(TableName=table_name)


def _pk(session_id: str) -> str:
    return f"SESSION#{session_id}"


def _version_sk(n: int) -> str:
    return f"VERSION#{n:08d}"


def _patch_sk(seq: int) -> str:
    return f"PATCH#{seq:08d}"


def _report_sk(n: int) -> str:
    return f"REPORT#{n:08d}"


def _msg_sk(seq: int) -> str:
    return f"MSG#{seq:08d}"


class DynamoSessionStore:
    def __init__(self, client: DynamoDBClient, table_name: str) -> None:
        self._client = client
        self._table = table_name

    # ------------------------------------------------------------- low level

    def _get_item(self, session_id: str, sk: str) -> _Item | None:
        resp = self._client.get_item(
            TableName=self._table,
            Key={"PK": {"S": _pk(session_id)}, "SK": {"S": sk}},
            ConsistentRead=True,
        )
        return resp.get("Item")

    def _require_item(self, session_id: str, sk: str) -> _Item:
        item = self._get_item(session_id, sk)
        if item is None:
            raise SessionNotFound(session_id)
        return item

    def _query_prefix(self, session_id: str, prefix: str) -> list[_Item]:
        items: list[_Item] = []
        kwargs: dict[str, object] = {}
        while True:
            resp = self._client.query(
                TableName=self._table,
                KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
                ExpressionAttributeValues={
                    ":pk": {"S": _pk(session_id)},
                    ":sk": {"S": prefix},
                },
                ConsistentRead=True,
                **kwargs,  # type: ignore[arg-type]
            )
            items.extend(resp["Items"])
            if "LastEvaluatedKey" not in resp:
                return items
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    @staticmethod
    def _meta_from_item(item: _Item) -> SessionMeta:
        return SessionMeta(
            session_id=item["session_id"]["S"],
            category=item["category"]["S"],
            created_at=datetime.fromisoformat(item["created_at"]["S"]),
            version_count=int(item["version_count"]["N"]),
            draft_revision=int(item["draft_revision"]["N"]),
            patch_count=int(item["patch_count"]["N"]),
            report_count=int(item["report_count"]["N"]),
            message_count=int(item["message_count"]["N"]),
        )

    def _get_idemp(self, session_id: str, kind: str, key: str) -> int | None:
        item = self._get_item(session_id, f"IDEMP#{kind}:{key}")
        return int(item["value"]["N"]) if item is not None else None

    def _idemp_put(
        self, session_id: str, kind: str, key: str, value: int
    ) -> TransactWriteItemTypeDef:
        return {
            "Put": {
                "TableName": self._table,
                "Item": {
                    "PK": {"S": _pk(session_id)},
                    "SK": {"S": f"IDEMP#{kind}:{key}"},
                    "value": {"N": str(value)},
                },
                "ConditionExpression": "attribute_not_exists(SK)",
            }
        }

    # ------------------------------------------------------------ public API

    async def create_session(
        self,
        *,
        session_id: str,
        category: str,
        model_card: Json,
        category_data: Json,
        report: Json,
        now: datetime,
    ) -> SessionMeta:
        return await asyncio.to_thread(
            self._create_session_sync, session_id, category, model_card, category_data, report, now
        )

    def _create_session_sync(
        self,
        session_id: str,
        category: str,
        model_card: Json,
        category_data: Json,
        report: Json,
        now: datetime,
    ) -> SessionMeta:
        pk = _pk(session_id)
        card_json = json.dumps(model_card)
        at = now.isoformat()
        items: list[TransactWriteItemTypeDef] = [
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": "META"},
                        "session_id": {"S": session_id},
                        "category": {"S": category},
                        "created_at": {"S": at},
                        "version_count": {"N": "1"},
                        "draft_revision": {"N": "1"},
                        "patch_count": {"N": "0"},
                        "report_count": {"N": "1"},
                        "message_count": {"N": "0"},
                    },
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": "DRAFT"},
                        "card": {"S": card_json},
                        "base_version": {"N": "1"},
                        "window": {"S": "[]"},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": "DATA"},
                        "body": {"S": json.dumps(category_data)},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _version_sk(1)},
                        "card": {"S": card_json},
                        "created_at": {"S": at},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _report_sk(1)},
                        "body": {"S": json.dumps(report)},
                        "created_at": {"S": at},
                    },
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            raise SessionAlreadyExists(session_id) from exc
        return SessionMeta(
            session_id=session_id,
            category=category,
            created_at=now,
            version_count=1,
            draft_revision=1,
            patch_count=0,
            report_count=1,
            message_count=0,
        )

    async def list_sessions(self) -> list[SessionMeta]:
        return await asyncio.to_thread(self._list_sessions_sync)

    def _list_sessions_sync(self) -> list[SessionMeta]:
        metas: list[SessionMeta] = []
        kwargs: dict[str, object] = {}
        while True:
            resp = self._client.scan(
                TableName=self._table,
                FilterExpression="SK = :sk",
                ExpressionAttributeValues={":sk": {"S": "META"}},
                **kwargs,  # type: ignore[arg-type]
            )
            metas.extend(self._meta_from_item(i) for i in resp["Items"])
            if "LastEvaluatedKey" not in resp:
                return sorted(metas, key=lambda m: m.created_at)
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    async def get_meta(self, session_id: str) -> SessionMeta:
        return await asyncio.to_thread(
            lambda: self._meta_from_item(self._require_item(session_id, "META"))
        )

    async def get_card(self, session_id: str, ref: CardRef) -> Json:
        return await asyncio.to_thread(self._get_card_sync, session_id, ref)

    def _get_card_sync(self, session_id: str, ref: CardRef) -> Json:
        if ref == "draft":
            return json.loads(self._require_item(session_id, "DRAFT")["card"]["S"])
        self._require_item(session_id, "META")
        item = self._get_item(session_id, _version_sk(ref))
        if item is None:
            raise VersionNotFound(f"session {session_id} has no version {ref}")
        return json.loads(item["card"]["S"])

    async def get_category_data(self, session_id: str) -> Json:
        return await asyncio.to_thread(
            lambda: json.loads(self._require_item(session_id, "DATA")["body"]["S"])
        )

    async def put_category_data(self, session_id: str, data: Json) -> None:
        # phase-2 primitive; see SessionStore.put_category_data
        def write() -> None:
            self._require_item(session_id, "META")
            self._client.put_item(
                TableName=self._table,
                Item={
                    "PK": {"S": _pk(session_id)},
                    "SK": {"S": "DATA"},
                    "body": {"S": json.dumps(data)},
                },
            )

        await asyncio.to_thread(write)

    async def get_draft(self, session_id: str) -> Draft:
        return await asyncio.to_thread(self._get_draft_sync, session_id)

    def _get_draft_sync(self, session_id: str) -> Draft:
        meta = self._meta_from_item(self._require_item(session_id, "META"))
        item = self._require_item(session_id, "DRAFT")
        window = tuple(patch_from_dict(d) for d in json.loads(item["window"]["S"]))
        return Draft(
            base_version=int(item["base_version"]["N"]),
            card=json.loads(item["card"]["S"]),
            patches=window,
            revision=meta.draft_revision,
        )

    async def record_patch(
        self, session_id: str, draft: Draft, patch: AppliedPatch, *, expected_revision: int
    ) -> None:
        await asyncio.to_thread(
            self._record_patch_sync, session_id, draft, patch, expected_revision
        )

    def _record_patch_sync(
        self, session_id: str, draft: Draft, patch: AppliedPatch, expected_revision: int
    ) -> None:
        self._require_item(session_id, "META")
        pk = _pk(session_id)
        window_json = json.dumps([patch_to_dict(p) for p in draft.patches])
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "META"}},
                    "UpdateExpression": "SET draft_revision = :new, patch_count = :seq",
                    "ConditionExpression": "draft_revision = :expected",
                    "ExpressionAttributeValues": {
                        ":new": {"N": str(draft.revision)},
                        ":seq": {"N": str(patch.seq)},
                        ":expected": {"N": str(expected_revision)},
                    },
                }
            },
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "DRAFT"}},
                    "UpdateExpression": "SET card = :card, #w = :window",
                    "ExpressionAttributeNames": {"#w": "window"},
                    "ExpressionAttributeValues": {
                        ":card": {"S": json.dumps(draft.card)},
                        ":window": {"S": window_json},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _patch_sk(patch.seq)},
                        "body": {"S": json.dumps(patch_to_dict(patch))},
                        "base_version": {"N": str(draft.base_version)},
                    },
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            raise RevisionConflict(
                f"expected revision {expected_revision}; the draft moved underneath us"
            ) from exc

    async def create_checkpoint(
        self, session_id: str, *, idempotency_key: str | None, now: datetime
    ) -> tuple[int, Json]:
        return await asyncio.to_thread(
            self._create_checkpoint_sync, session_id, idempotency_key, now
        )

    def _create_checkpoint_sync(
        self, session_id: str, idempotency_key: str | None, now: datetime
    ) -> tuple[int, Json]:
        if idempotency_key is not None:
            hit = self._get_idemp(session_id, "checkpoint", idempotency_key)
            if hit is not None:
                return hit, self._get_card_sync(session_id, hit)
        meta = self._meta_from_item(self._require_item(session_id, "META"))
        draft_item = self._require_item(session_id, "DRAFT")
        card_json = draft_item["card"]["S"]
        version = meta.version_count + 1
        pk = _pk(session_id)
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "META"}},
                    "UpdateExpression": "SET version_count = :n, draft_revision = :new",
                    "ConditionExpression": "version_count = :old AND draft_revision = :expected",
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(version)},
                        ":old": {"N": str(meta.version_count)},
                        ":new": {"N": str(meta.draft_revision + 1)},
                        ":expected": {"N": str(meta.draft_revision)},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _version_sk(version)},
                        "card": {"S": card_json},
                        "created_at": {"S": now.isoformat()},
                    },
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "DRAFT"}},
                    "UpdateExpression": "SET base_version = :n, #w = :empty",
                    "ExpressionAttributeNames": {"#w": "window"},
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(version)},
                        ":empty": {"S": "[]"},
                    },
                }
            },
        ]
        if idempotency_key is not None:
            items.append(self._idemp_put(session_id, "checkpoint", idempotency_key, version))
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if idempotency_key is not None:
                hit = self._get_idemp(session_id, "checkpoint", idempotency_key)
                if hit is not None:
                    return hit, self._get_card_sync(session_id, hit)
            raise RevisionConflict("checkpoint lost a race with another draft write") from exc
        return version, json.loads(card_json)

    async def list_versions(self, session_id: str) -> list[VersionInfo]:
        return await asyncio.to_thread(self._list_versions_sync, session_id)

    def _list_versions_sync(self, session_id: str) -> list[VersionInfo]:
        self._require_item(session_id, "META")
        return [
            VersionInfo(
                version=int(item["SK"]["S"].removeprefix("VERSION#")),
                created_at=datetime.fromisoformat(item["created_at"]["S"]),
            )
            for item in self._query_prefix(session_id, "VERSION#")
        ]

    async def add_report(
        self, session_id: str, report: Json, *, idempotency_key: str | None, now: datetime
    ) -> int:
        return await asyncio.to_thread(
            self._add_report_sync, session_id, report, idempotency_key, now
        )

    def _add_report_sync(
        self, session_id: str, report: Json, idempotency_key: str | None, now: datetime
    ) -> int:
        if idempotency_key is not None:
            hit = self._get_idemp(session_id, "report", idempotency_key)
            if hit is not None:
                return hit
        meta = self._meta_from_item(self._require_item(session_id, "META"))
        n = meta.report_count + 1
        pk = _pk(session_id)
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "META"}},
                    "UpdateExpression": "SET report_count = :n",
                    "ConditionExpression": "report_count = :old",
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(n)},
                        ":old": {"N": str(meta.report_count)},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _report_sk(n)},
                        "body": {"S": json.dumps(report)},
                        "created_at": {"S": now.isoformat()},
                    },
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
        ]
        if idempotency_key is not None:
            items.append(self._idemp_put(session_id, "report", idempotency_key, n))
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            if idempotency_key is not None:
                hit = self._get_idemp(session_id, "report", idempotency_key)
                if hit is not None:
                    return hit
            raise RevisionConflict("report write lost a race") from exc
        return n

    async def get_report(self, session_id: str, n: int | Literal["latest"]) -> Json:
        return await asyncio.to_thread(self._get_report_sync, session_id, n)

    def _get_report_sync(self, session_id: str, n: int | Literal["latest"]) -> Json:
        meta = self._meta_from_item(self._require_item(session_id, "META"))
        key = meta.report_count if n == "latest" else n
        item = self._get_item(session_id, _report_sk(key))
        if item is None:
            raise ReportNotFound(f"session {session_id} has no report {n}")
        return json.loads(item["body"]["S"])

    async def list_patches(self, session_id: str) -> list[AppliedPatch]:
        return await asyncio.to_thread(self._list_patches_sync, session_id)

    def _list_patches_sync(self, session_id: str) -> list[AppliedPatch]:
        self._require_item(session_id, "META")
        return [
            patch_from_dict(json.loads(item["body"]["S"]))
            for item in self._query_prefix(session_id, "PATCH#")
        ]

    async def append_message(self, session_id: str, message: Json, *, now: datetime) -> int:
        return await asyncio.to_thread(self._append_message_sync, session_id, message, now)

    def _append_message_sync(self, session_id: str, message: Json, now: datetime) -> int:
        meta = self._meta_from_item(self._require_item(session_id, "META"))
        seq = meta.message_count + 1
        pk = _pk(session_id)
        items: list[TransactWriteItemTypeDef] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": {"PK": {"S": pk}, "SK": {"S": "META"}},
                    "UpdateExpression": "SET message_count = :n",
                    "ConditionExpression": "message_count = :old",
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(seq)},
                        ":old": {"N": str(meta.message_count)},
                    },
                }
            },
            {
                "Put": {
                    "TableName": self._table,
                    "Item": {
                        "PK": {"S": pk},
                        "SK": {"S": _msg_sk(seq)},
                        "body": {"S": json.dumps(message)},
                        "created_at": {"S": now.isoformat()},
                    },
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
        ]
        try:
            self._client.transact_write_items(TransactItems=items)
        except self._client.exceptions.TransactionCanceledException as exc:
            raise RevisionConflict("message write lost a race") from exc
        return seq

    async def list_messages(self, session_id: str) -> list[Json]:
        return await asyncio.to_thread(self._list_messages_sync, session_id)

    def _list_messages_sync(self, session_id: str) -> list[Json]:
        self._require_item(session_id, "META")
        return [
            {
                "seq": int(item["SK"]["S"].removeprefix("MSG#")),
                "created_at": item["created_at"]["S"],
                "body": json.loads(item["body"]["S"]),
            }
            for item in self._query_prefix(session_id, "MSG#")
        ]

    async def get_agent_state(self, session_id: str) -> Json:
        def read() -> Json:
            self._require_item(session_id, "META")
            item = self._get_item(session_id, "AGENT")
            return json.loads(item["body"]["S"]) if item is not None else {}

        return await asyncio.to_thread(read)

    async def put_agent_state(self, session_id: str, state: Json) -> None:
        def write() -> None:
            self._require_item(session_id, "META")
            self._client.put_item(
                TableName=self._table,
                Item={
                    "PK": {"S": _pk(session_id)},
                    "SK": {"S": "AGENT"},
                    "body": {"S": json.dumps(state)},
                },
            )

        await asyncio.to_thread(write)

    async def ping(self) -> None:
        await asyncio.to_thread(lambda: self._client.describe_table(TableName=self._table))

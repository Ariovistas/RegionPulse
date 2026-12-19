"""In-memory stand-in for the slice of the DynamoDB client API that ``DynamoStore`` uses.

It understands exactly the key-condition and condition expressions the store sends and refuses
anything else, so a typo in an expression fails a test instead of silently matching. It also keeps
an ordered change log, like a DynamoDB stream, which the local replication emulator reads.
It does not model throughput, eventual consistency windows or item size limits beyond a 400 KB check.
"""

from __future__ import annotations

import threading
from typing import Any

MAX_ITEM_BYTES = 400 * 1024


class FakeClientError(Exception):
    """Shaped like botocore's ClientError: ``exc.response["Error"]["Code"]``."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}")
        self.response = {"Error": {"Code": code, "Message": message}}


def _val(attr: dict[str, Any]) -> Any:
    (t, v), = attr.items()
    if t == "S":
        return v
    if t == "N":
        return float(v)
    raise FakeClientError("ValidationException", f"unsupported attribute type {t}")


class FakeDynamoClient:
    def __init__(self, region_name: str) -> None:
        self.region_name = region_name
        self._tables: dict[str, dict[tuple[str, str], dict]] = {}
        self._indexes: dict[str, dict[str, tuple[str, str]]] = {}
        self._stream: dict[str, list[tuple[int, dict]]] = {}
        self._seq = 0
        self._lock = threading.RLock()
        self.calls: list[str] = []
        self.fail_next: str | None = None  # e.g. "ProvisionedThroughputExceededException"

    # -- admin (what Terraform would create) -----------------------------------------------
    def create_table(self, TableName: str, KeySchema=None, GlobalSecondaryIndexes=None, **_: Any) -> dict:
        with self._lock:
            self._tables.setdefault(TableName, {})
            self._stream.setdefault(TableName, [])
            idx = {}
            for gsi in GlobalSecondaryIndexes or []:
                hash_key = next(k["AttributeName"] for k in gsi["KeySchema"] if k["KeyType"] == "HASH")
                range_key = next(k["AttributeName"] for k in gsi["KeySchema"] if k["KeyType"] == "RANGE")
                idx[gsi["IndexName"]] = (hash_key, range_key)
            self._indexes[TableName] = idx
        return {"TableDescription": {"TableName": TableName, "TableStatus": "ACTIVE"}}

    def describe_table(self, TableName: str) -> dict:
        t = self._table(TableName)
        return {"Table": {"TableName": TableName, "ItemCount": len(t), "TableStatus": "ACTIVE"}}

    # -- data plane ------------------------------------------------------------------------
    def _table(self, name: str) -> dict:
        self.calls.append(name)
        if self.fail_next:
            code, self.fail_next = self.fail_next, None
            raise FakeClientError(code, "injected failure")
        if name not in self._tables:
            raise FakeClientError("ResourceNotFoundException", f"table {name} not found")
        return self._tables[name]

    def put_item(self, TableName: str, Item: dict, ConditionExpression: str | None = None, **_: Any) -> dict:
        with self._lock:
            t = self._table(TableName)
            if len(repr(Item)) > MAX_ITEM_BYTES:
                raise FakeClientError("ValidationException", "item too large")
            key = (_val(Item["pk"]), _val(Item["sk"]))
            if ConditionExpression is not None:
                if ConditionExpression != "attribute_not_exists(pk) AND attribute_not_exists(sk)":
                    raise FakeClientError("ValidationException", f"unsupported condition {ConditionExpression!r}")
                if key in t:
                    raise FakeClientError("ConditionalCheckFailedException", "the conditional request failed")
            t[key] = dict(Item)
            self._seq += 1
            self._stream[TableName].append((self._seq, dict(Item)))
        return {}

    def get_item(self, TableName: str, Key: dict, ConsistentRead: bool = False, **_: Any) -> dict:
        with self._lock:
            item = self._table(TableName).get((_val(Key["pk"]), _val(Key["sk"])))
        return {"Item": dict(item)} if item else {}

    def delete_item(self, TableName: str, Key: dict, ReturnValues: str = "NONE", **_: Any) -> dict:
        with self._lock:
            old = self._table(TableName).pop((_val(Key["pk"]), _val(Key["sk"])), None)
        return {"Attributes": old} if (old and ReturnValues == "ALL_OLD") else {}

    def query(self, TableName: str, KeyConditionExpression: str, ExpressionAttributeValues: dict,
              ScanIndexForward: bool = True, Limit: int | None = None, IndexName: str | None = None,
              ConsistentRead: bool = False, **_: Any) -> dict:
        with self._lock:
            t = self._table(TableName)
            v = {k: _val(a) for k, a in ExpressionAttributeValues.items()}
            if IndexName is None:
                hk, rk = "pk", "sk"
                if KeyConditionExpression == "pk = :pk":
                    def match(item):
                        return _val(item[hk]) == v[":pk"]
                elif KeyConditionExpression == "pk = :pk AND sk < :sk":
                    def match(item):
                        return _val(item[hk]) == v[":pk"] and _val(item[rk]) < v[":sk"]
                else:
                    raise FakeClientError("ValidationException", f"unsupported key condition {KeyConditionExpression!r}")
            else:
                if IndexName not in self._indexes.get(TableName, {}):
                    raise FakeClientError("ValidationException", f"no index {IndexName}")
                if ConsistentRead:
                    raise FakeClientError("ValidationException", "consistent reads are not supported on a GSI")
                hk, rk = self._indexes[TableName][IndexName]
                if KeyConditionExpression != f"{hk} = :k AND begins_with({rk}, :p)":
                    raise FakeClientError("ValidationException", f"unsupported key condition {KeyConditionExpression!r}")

                def match(item):
                    return hk in item and _val(item[hk]) == v[":k"] and str(_val(item[rk])).startswith(v[":p"])
            items = sorted((i for i in t.values() if match(i)), key=lambda i: _val(i[rk]), reverse=not ScanIndexForward)
            if Limit is not None:
                items = items[:Limit]
        return {"Items": [dict(i) for i in items], "Count": len(items)}

    # -- local replication emulator only (stands in for global-table replication) ----------
    def stream_records(self, TableName: str, after_seq: int, limit: int = 500) -> list[tuple[int, dict]]:
        with self._lock:
            self._table(TableName)
            return [(s, dict(i)) for s, i in self._stream[TableName] if s > after_seq][:limit]

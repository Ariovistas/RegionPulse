"""``DynamoStore``: the regional store on DynamoDB, with the same contract as ``RegionStore``.

Table layout (one global table for events, one regional, never-replicated table for control):

* events: ``pk`` (S, HASH) / ``sk`` (S, RANGE); attributes ``kind``, ``owner_region``, ``body`` (canonical
  JSON string), ``payload_hash``, ``origin``, ``recorded_at`` (N); GSI ``kind-index`` on
  ``gsi1pk`` = kind / ``gsi1sk`` = pk#sk for the small, bounded incident listing.
* control: ``pk`` = "control" | "conflict" | "meta", ``sk`` = key; holds fault flags, the readiness
  sentinel and conflict records. Control is regional so a lab fault can never replicate.

Every create is ``attribute_not_exists(pk) AND attribute_not_exists(sk)``: an identical replay returns
"replay", a different payload for an existing key is recorded as a conflict and refused, exactly as
the SQLite store does. The shared contract tests in tests/test_store_contract.py run against both.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from typing import Any

from ..canonical import canonical_json
from ..store import KINDS, ConflictError, OwnershipError, Row, StoreUnavailable, payload_hash

UNAVAILABLE_CODES = {"ResourceNotFoundException", "ProvisionedThroughputExceededException", "ThrottlingException",
                     "InternalServerError", "ServiceUnavailable", "RequestLimitExceeded"}
COND = "attribute_not_exists(pk) AND attribute_not_exists(sk)"


INDEXED_KINDS = frozenset({"inc"})


def _code(exc: Exception) -> str | None:
    return (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")


def events_table_spec(name: str) -> dict[str, Any]:
    """What Terraform creates (infra/modules/table); used to set up the fake in tests and the demo."""
    return {"TableName": name, "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            "AttributeDefinitions": [{"AttributeName": a, "AttributeType": "S"} for a in ("pk", "sk", "gsi1pk", "gsi1sk")],
            "GlobalSecondaryIndexes": [{"IndexName": "kind-index", "Projection": {"ProjectionType": "ALL"},
                                        "KeySchema": [{"AttributeName": "gsi1pk", "KeyType": "HASH"},
                                                      {"AttributeName": "gsi1sk", "KeyType": "RANGE"}]}]}


def control_table_spec(name: str) -> dict[str, Any]:
    return {"TableName": name, "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"},
                                     {"AttributeName": "sk", "AttributeType": "S"}]}


class DynamoStore:
    def __init__(self, client, region: str, clock, events_table: str = "regionpulse-events",
                 control_table: str | None = None) -> None:
        self.client = client
        self.region = region
        self.clock = clock
        self.events = events_table
        self.control = control_table or f"regionpulse-control-{region}"
        self.unavailable = False
        self.path = f"dynamodb://{region}/{events_table}"
        self._lock = threading.RLock()

    @classmethod
    def create_local(cls, client, region: str, clock, events_table: str = "regionpulse-events") -> DynamoStore:
        """Create both tables on a fake client and write the readiness sentinel."""
        store = cls(client, region, clock, events_table)
        client.create_table(**events_table_spec(events_table))
        client.create_table(**control_table_spec(store.control))
        store._call("put_item", TableName=store.control,
                    Item={"pk": {"S": "meta"}, "sk": {"S": "sentinel"}, "value": {"S": region}})
        return store

    # -- plumbing ------------------------------------------------------------------------
    def _call(self, op: str, **kw: Any) -> dict:
        if self.unavailable:
            raise StoreUnavailable(f"store for {self.region} is unavailable")
        try:
            return getattr(self.client, op)(**kw)
        except Exception as exc:
            if _code(exc) in UNAVAILABLE_CODES:
                raise StoreUnavailable(f"{self.region}: {_code(exc)}") from None
            raise

    @staticmethod
    def _to_item(kind: str, pk: str, sk: str, owner: str, stored: dict, h: str, origin: str, at: float) -> dict:
        item = {"pk": {"S": pk}, "sk": {"S": sk}, "kind": {"S": kind}, "owner_region": {"S": owner},
                "body": {"S": canonical_json(stored).decode("utf-8")}, "payload_hash": {"S": h},
                "origin": {"S": origin}, "recorded_at": {"N": repr(float(at))}}
        if kind in INDEXED_KINDS:
            item["gsi1pk"] = {"S": kind}
            item["gsi1sk"] = {"S": f"{pk}#{sk}"}
        return item

    @staticmethod
    def _row(item: dict, seq: int = 0) -> Row:
        return Row(seq, item["kind"]["S"], item["pk"]["S"], item["sk"]["S"], item["owner_region"]["S"],
                   json.loads(item["body"]["S"]), item["payload_hash"]["S"], item["origin"]["S"],
                   float(item["recorded_at"]["N"]))

    # -- writes --------------------------------------------------------------------------
    def _insert(self, kind: str, pk: str, sk: str, owner: str, body: dict, origin: str) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        h = payload_hash(body)
        stored = dict(body, payload_hash=h)
        item = self._to_item(kind, pk, sk, owner, stored, h, origin, self.clock.now())
        with self._lock:
            try:
                self._call("put_item", TableName=self.events, Item=item, ConditionExpression=COND)
                return "created"
            except StoreUnavailable:
                raise
            except Exception as exc:
                if _code(exc) != "ConditionalCheckFailedException":
                    raise
            existing = self._call("get_item", TableName=self.events, Key={"pk": {"S": pk}, "sk": {"S": sk}},
                                  ConsistentRead=True).get("Item")
            if existing and existing["payload_hash"]["S"] == h:
                return "replay"
            now = self.clock.now()
            self._call("put_item", TableName=self.control, Item={
                "pk": {"S": "conflict"}, "sk": {"S": f"{now:020.6f}#{pk}#{sk}#{h[:16]}"},
                "value": {"S": json.dumps({"pk": pk, "sk": sk, "existing_hash": existing["payload_hash"]["S"] if existing else None,
                                           "incoming_hash": h, "source": origin, "detected_at": now})}})
            raise ConflictError(f"{pk}/{sk}: existing payload differs")

    def put_local(self, kind: str, pk: str, sk: str, owner_region: str, body: dict) -> str:
        if owner_region != self.region or f"#{self.region}" not in pk:
            raise OwnershipError(f"{self.region} may not write stream {pk} owned by {owner_region}")
        return self._insert(kind, pk, sk, owner_region, body, "local")

    def apply_replicated(self, row: Row) -> str:
        if row.owner_region == self.region:
            raise OwnershipError(f"replicated row for {row.pk} claims to be owned by {self.region}")
        body = {k: v for k, v in row.body.items() if k != "payload_hash"}
        if payload_hash(body) != row.payload_hash:
            raise ConflictError(f"{row.pk}/{row.sk}: payload hash does not match body (truncated or tampered)")
        try:
            return self._insert(row.kind, row.pk, row.sk, row.owner_region, body, "replicated")
        except ConflictError:
            return "conflict"

    # -- reads ---------------------------------------------------------------------------
    def get(self, pk: str, sk: str) -> Row | None:
        item = self._call("get_item", TableName=self.events, Key={"pk": {"S": pk}, "sk": {"S": sk}}).get("Item")
        return self._row(item) if item else None

    def query_stream(self, pk: str, limit: int = 10, before_sk: str | None = None) -> list[Row]:
        limit = max(1, min(int(limit), 100))
        if before_sk is None:
            res = self._call("query", TableName=self.events, KeyConditionExpression="pk = :pk",
                             ExpressionAttributeValues={":pk": {"S": pk}}, ScanIndexForward=False, Limit=limit)
        else:
            res = self._call("query", TableName=self.events, KeyConditionExpression="pk = :pk AND sk < :sk",
                             ExpressionAttributeValues={":pk": {"S": pk}, ":sk": {"S": before_sk}},
                             ScanIndexForward=False, Limit=limit)
        return [self._row(i) for i in res["Items"]]

    def query_prefix(self, kind: str, pk_prefix: str, limit: int = 500) -> list[Row]:
        # The kind-index is sparse on purpose: only incident rows carry gsi1pk, so the high-volume
        # observation and heartbeat writes never pay for a second index write. Reads of those go by pk.
        if kind not in INDEXED_KINDS:
            raise ValueError(f"the DynamoDB adapter only indexes {sorted(INDEXED_KINDS)} for prefix queries")
        res = self._call("query", TableName=self.events, IndexName="kind-index",
                         KeyConditionExpression="gsi1pk = :k AND begins_with(gsi1sk, :p)",
                         ExpressionAttributeValues={":k": {"S": kind}, ":p": {"S": pk_prefix}}, Limit=limit)
        return [self._row(i) for i in res["Items"]]

    def rows_after(self, seq: int, limit: int = 500) -> list[Row]:
        """Local emulation only: DynamoDB global tables replicate by themselves on AWS."""
        if not hasattr(self.client, "stream_records"):
            raise NotImplementedError("on AWS, global table replication replaces the local replication emulator")
        if self.unavailable:
            raise StoreUnavailable(f"store for {self.region} is unavailable")
        return [self._row(i, s) for s, i in self.client.stream_records(self.events, seq, limit)
                if i["origin"]["S"] == "local"]

    def has_keys(self, keys: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
        return {(pk, sk) for pk, sk in keys if self.get(pk, sk) is not None}

    def conflicts(self) -> list[dict]:
        res = self._call("query", TableName=self.control, KeyConditionExpression="pk = :pk",
                         ExpressionAttributeValues={":pk": {"S": "conflict"}}, ScanIndexForward=True)
        return [json.loads(i["value"]["S"]) for i in res["Items"]]

    def read_sentinel(self) -> str:
        item = self._call("get_item", TableName=self.control, Key={"pk": {"S": "meta"}, "sk": {"S": "sentinel"}},
                          ConsistentRead=True).get("Item")
        if not item or item["value"]["S"] != self.region:
            raise StoreUnavailable("readiness sentinel missing or wrong region")
        return self.region

    def count(self) -> int:
        """Approximate on AWS (ItemCount refreshes about every six hours); exact on the fake."""
        return int(self._call("describe_table", TableName=self.events)["Table"]["ItemCount"])

    # -- control (regional, never replicated) --------------------------------------------
    def control_get(self, key: str) -> dict | None:
        item = self._call("get_item", TableName=self.control, Key={"pk": {"S": "control"}, "sk": {"S": key}},
                          ConsistentRead=True).get("Item")
        return json.loads(item["value"]["S"]) if item else None

    def control_put_if_absent(self, key: str, value: dict) -> bool:
        try:
            self._call("put_item", TableName=self.control, ConditionExpression=COND,
                       Item={"pk": {"S": "control"}, "sk": {"S": key}, "value": {"S": json.dumps(value)}})
            return True
        except StoreUnavailable:
            raise
        except Exception as exc:
            if _code(exc) == "ConditionalCheckFailedException":
                return False
            raise

    def control_delete(self, key: str) -> bool:
        res = self.client.delete_item(TableName=self.control, Key={"pk": {"S": "control"}, "sk": {"S": key}},
                                      ReturnValues="ALL_OLD")
        return bool(res.get("Attributes"))

    def backup_to(self, dest):
        raise NotImplementedError("on AWS, restore uses DynamoDB point-in-time recovery into a new table")

    def close(self) -> None:
        pass


def make_boto3_client(region: str):  # pragma: no cover - needs boto3 and credentials; never called in tests
    import boto3  # optional extra: pip install -e ".[aws]"

    return boto3.client("dynamodb", region_name=region)

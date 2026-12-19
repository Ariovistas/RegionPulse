"""RP-C004 store contract (T04A-T04C), run against both backends: SQLite and the DynamoDB adapter on a fake client."""
import pytest

from regionpulse.aws.dynamo import DynamoStore
from regionpulse.aws.fake_dynamo import FakeDynamoClient
from regionpulse.store import ConflictError, OwnershipError, RegionStore, Row, StoreUnavailable, payload_hash

BACKENDS = ["sqlite", "dynamodb-fake"]


def make(backend, region, tmp_path, clock):
    if backend == "sqlite":
        return RegionStore(tmp_path / f"{region}.sqlite", region, clock)
    return DynamoStore.create_local(FakeDynamoClient(region), region, clock)


@pytest.fixture(params=BACKENDS)
def pair(request, tmp_path, clock):
    a = make(request.param, "region-a", tmp_path, clock)
    b = make(request.param, "region-b", tmp_path, clock)
    yield a, b
    a.close(), b.close()


def obs(slot, result="success", region="region-a"):
    return {"service": "svc", "producer_region": region, "slot_epoch": slot, "result": result}


def pk(region="region-a"):
    return f"OBS#svc#{region}"


def test_t04a_create_then_replay(pair):
    a, _ = pair
    assert a.put_local("obs", pk(), "2026-12-17T10:00:00Z", "region-a", obs(1)) == "created"
    assert a.put_local("obs", pk(), "2026-12-17T10:00:00Z", "region-a", obs(1)) == "replay"
    assert a.count() == 1


def test_t04a_conflict_never_overwrites(pair):
    a, _ = pair
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    with pytest.raises(ConflictError):
        a.put_local("obs", pk(), "s1", "region-a", obs(1, "failure"))
    assert a.get(pk(), "s1").body["result"] == "success"
    assert len(a.conflicts()) == 1


@pytest.mark.parametrize("owner", ["region-a", "region-b"])
def test_t04a_cross_region_write_refused(pair, owner):
    _, b = pair
    with pytest.raises(OwnershipError):
        b.put_local("obs", pk("region-a"), "s1", owner, obs(1))


def test_unknown_kind_rejected(pair):
    a, _ = pair
    with pytest.raises(ValueError):
        a.put_local("nope", pk(), "s1", "region-a", obs(1))


def test_get_missing_is_none(pair):
    a, _ = pair
    assert a.get(pk(), "missing") is None


def test_payload_hash_recorded(pair):
    a, _ = pair
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    row = a.get(pk(), "s1")
    assert row.payload_hash == payload_hash(obs(1)) == row.body["payload_hash"]
    assert row.origin == "local" and row.owner_region == "region-a"


def test_t04b_replicated_row_applies_once(pair):
    a, b = pair
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    row = a.get(pk(), "s1")
    assert b.apply_replicated(row) == "created"
    assert b.apply_replicated(row) == "replay"
    got = b.get(pk(), "s1")
    assert got.origin == "replicated" and got.body["result"] == "success"


def test_t04b_replicated_tamper_rejected(pair):
    a, b = pair
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    row = a.get(pk(), "s1")
    bad = Row(row.seq, row.kind, row.pk, row.sk, row.owner_region, dict(row.body, result="failure"),
              row.payload_hash, row.origin, row.recorded_at)
    with pytest.raises(Exception):  # noqa: B017 - either backend's integrity error
        b.apply_replicated(bad)
    assert b.get(pk(), "s1") is None


def test_replicated_row_for_own_region_refused(pair):
    a, b = pair
    b.put_local("obs", pk("region-b"), "s1", "region-b", obs(1, region="region-b"))
    row = b.get(pk("region-b"), "s1")
    with pytest.raises(OwnershipError):
        b.apply_replicated(row)


def test_query_stream_newest_first_with_cursor(pair):
    a, _ = pair
    for i in range(5):
        a.put_local("obs", pk(), f"2026-12-17T10:0{i}:00Z", "region-a", obs(i))
    rows = a.query_stream(pk(), limit=3)
    assert [r.sk[-6:-4] for r in rows] == ["04", "03", "02"]
    older = a.query_stream(pk(), limit=10, before_sk=rows[-1].sk)
    assert [r.sk[-6:-4] for r in older] == ["01", "00"]


def test_query_prefix_incidents(pair):
    a, _ = pair
    assert a.query_prefix("inc", "INC#") == []
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    a.put_local("inc", "INC#region-a#INC-2026-001", "v1", "region-a", {"incident_id": "2026-001", "title": "t"})
    a.put_local("inc", "INC#region-a#INC-2026-002", "v1", "region-a", {"incident_id": "2026-002", "title": "t"})
    assert sorted(r.pk for r in a.query_prefix("inc", "INC#")) == ["INC#region-a#INC-2026-001", "INC#region-a#INC-2026-002"]
    assert [r.pk for r in a.query_prefix("inc", "INC#region-a#INC-2026-002")] == ["INC#region-a#INC-2026-002"]


def test_sqlite_prefix_any_kind(tmp_path, clock):
    s = RegionStore(tmp_path / "a.sqlite", "region-a", clock)
    try:
        s.put_local("obs", pk(), "s1", "region-a", obs(1))
        assert [r.pk for r in s.query_prefix("obs", "OBS#")] == [pk()]
    finally:
        s.close()


def test_dynamo_prefix_index_is_sparse(clock):
    s = DynamoStore.create_local(FakeDynamoClient("region-a"), "region-a", clock)
    s.put_local("obs", pk(), "s1", "region-a", obs(1))
    assert "gsi1pk" not in s.client.get_item(TableName=s.events, Key={"pk": {"S": pk()}, "sk": {"S": "s1"}})["Item"]
    with pytest.raises(ValueError):
        s.query_prefix("obs", "OBS#")


def test_rows_after_feeds_replication_in_order(pair):
    a, _ = pair
    for i in range(4):
        a.put_local("obs", pk(), f"s{i}", "region-a", obs(i))
    rows = a.rows_after(0)
    assert [r.sk for r in rows] == ["s0", "s1", "s2", "s3"]
    assert [r.sk for r in a.rows_after(rows[1].seq)] == ["s2", "s3"]
    assert a.rows_after(rows[-1].seq) == []


def test_has_keys(pair):
    a, _ = pair
    a.put_local("obs", pk(), "s1", "region-a", obs(1))
    assert a.has_keys([(pk(), "s1"), (pk(), "s2")]) == {(pk(), "s1")}


def test_read_sentinel_is_region(pair):
    a, b = pair
    assert a.read_sentinel() == "region-a" and b.read_sentinel() == "region-b"


def test_unavailable_store_refuses_reads_and_writes(pair):
    a, _ = pair
    a.unavailable = True
    with pytest.raises(StoreUnavailable):
        a.put_local("obs", pk(), "s1", "region-a", obs(1))
    with pytest.raises(StoreUnavailable):
        a.read_sentinel()


def test_t04c_control_create_only_and_delete(pair):
    a, _ = pair
    assert a.control_put_if_absent("FAULT#x", {"expires_at": 1}) is True
    assert a.control_put_if_absent("FAULT#x", {"expires_at": 2}) is False
    assert a.control_get("FAULT#x") == {"expires_at": 1}
    assert a.control_delete("FAULT#x") is True
    assert a.control_delete("FAULT#x") is False
    assert a.control_get("FAULT#x") is None


def test_control_delete_works_while_unavailable(pair):
    """The independent stop path must work even when the data path is impaired."""
    a, _ = pair
    a.control_put_if_absent("FAULT#y", {"expires_at": 1})
    a.unavailable = True
    assert a.control_delete("FAULT#y") is True


def test_sqlite_bulk_load_validates(tmp_path, clock):
    s = RegionStore(tmp_path / "a.sqlite", "region-a", clock)
    try:
        n = s.bulk_load([("obs", pk(), "s1", "region-a", obs(1), "local"),
                         ("obs", pk("region-b"), "s1", "region-b", obs(1, region="region-b"), "replicated")])
        assert n == 2 and s.count() == 2
        assert s.bulk_load([("obs", pk(), "s1", "region-a", obs(1), "local")]) == 0  # ignored duplicate
        with pytest.raises(OwnershipError):
            s.bulk_load([("obs", pk("region-b"), "s9", "region-b", obs(1, region="region-b"), "local")])
        with pytest.raises(ValueError):
            s.bulk_load([("obs", pk(), "s9", "region-a", obs(1), "fixture")])
        with pytest.raises(ValueError):
            s.bulk_load([("zzz", pk(), "s9", "region-a", obs(1), "local")])
    finally:
        s.close()


def test_sqlite_backup_refuses_existing_target(tmp_path, clock):
    s = RegionStore(tmp_path / "a.sqlite", "region-a", clock)
    try:
        (tmp_path / "exists.sqlite").write_bytes(b"x")
        with pytest.raises(FileExistsError):
            s.backup_to(tmp_path / "exists.sqlite")
    finally:
        s.close()


def test_dynamo_backup_points_to_pitr(clock):
    s = DynamoStore.create_local(FakeDynamoClient("region-a"), "region-a", clock)
    with pytest.raises(NotImplementedError):
        s.backup_to("x")

import random

import pytest

from regionpulse.store import ConflictError, OwnershipError, RegionStore, StoreUnavailable, compare_restore


@pytest.fixture
def stores(tmp_path, clock):
    a = RegionStore(tmp_path / "a.sqlite", "region-a", clock)
    b = RegionStore(tmp_path / "b.sqlite", "region-b", clock)
    yield a, b
    a.close(), b.close()


def obs(slot, result="ok"):
    return {"service": "svc", "producer_region": "region-a", "slot_epoch": slot, "result": result}


def test_create_only_replay_and_conflict(stores):
    a, _ = stores
    assert a.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1)) == "created"
    assert a.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1)) == "replay"
    with pytest.raises(ConflictError):
        a.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1, "error"))
    assert a.get("OBS#svc#region-a", "s1").body["result"] == "ok"  # never last-write-wins
    assert len(a.conflicts()) == 1


def test_t04a_cross_region_writes_are_refused(stores):
    a, b = stores
    with pytest.raises(OwnershipError):
        b.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1))
    with pytest.raises(OwnershipError):
        b.put_local("obs", "OBS#svc#region-a", "s1", "region-b", obs(1))


def test_replicated_conflict_is_recorded_not_applied_and_tamper_is_rejected(stores):
    a, b = stores
    a.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1))
    row = a.rows_after(0)[0]
    assert b.apply_replicated(row) == "created"
    assert b.apply_replicated(row) == "replay"
    # A different payload for the same key arriving later is a conflict, not an overwrite.
    a2 = RegionStore(":memory:", "region-a", a.clock)
    a2.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1, "timeout"))
    assert b.apply_replicated(a2.rows_after(0)[0]) == "conflict"
    assert b.get("OBS#svc#region-a", "s1").body["result"] == "ok"
    tampered = a.rows_after(0)[0]
    tampered.body["result"] = "error"
    with pytest.raises(ConflictError):
        b.apply_replicated(tampered)
    with pytest.raises(OwnershipError):
        a.apply_replicated(row)  # our own stream coming back


def test_t04b_shuffled_insertion_matches_oracle(stores):
    a, _ = stores
    slots = list(range(1000))
    random.Random(7).shuffle(slots)
    for s in slots:
        a.put_local("obs", "OBS#svc#region-a", f"{s:06d}", "region-a", obs(s))
    got = [r.sk for r in a.query_stream("OBS#svc#region-a", limit=100)]
    assert got == [f"{s:06d}" for s in sorted(range(1000), reverse=True)][:100]
    page2 = [r.sk for r in a.query_stream("OBS#svc#region-a", limit=5, before_sk=got[-1])]
    assert page2 == [f"{s:06d}" for s in range(899, 894, -1)]


def test_unavailable_store_fails_closed(stores):
    a, _ = stores
    a.unavailable = True
    with pytest.raises(StoreUnavailable):
        a.read_sentinel()
    with pytest.raises(StoreUnavailable):
        a.query_stream("OBS#svc#region-a")


def test_control_rows_are_never_replicated(stores):
    a, b = stores
    a.control_put_if_absent("fault:single-api", {"expires_at": 1})
    a.put_local("obs", "OBS#svc#region-a", "s1", "region-a", obs(1))
    assert all(r.kind == "obs" for r in a.rows_after(0))
    assert not a.control_put_if_absent("fault:single-api", {"expires_at": 2})


def test_t16a_restore_into_new_file_and_compare(stores, tmp_path):
    a, _ = stores
    for s in range(5):
        a.put_local("obs", "OBS#svc#region-a", f"s{s}", "region-a", obs(s))
    expected = [(r.pk, r.sk, r.payload_hash) for r in a.query_stream("OBS#svc#region-a", limit=10)]
    restored = a.backup_to(tmp_path / "restore.sqlite")
    result = compare_restore(a, restored, expected)
    assert result["passed"] and result["original_rows"] == 5
    bad = compare_restore(a, restored, expected + [("OBS#svc#region-a", "missing", "x")])
    assert not bad["passed"] and bad["missing"] == ["OBS#svc#region-a/missing"]
    with pytest.raises(FileExistsError):
        a.backup_to(restored)

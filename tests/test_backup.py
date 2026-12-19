"""RP-C016 backup and restore rehearsal (T16A, T16B): restores go to a new store, compared read-only."""
import json
import sqlite3

import pytest

from regionpulse.backup import RestoreError, create_backup, expected_events, rehearse, restore_backup
from regionpulse.store import RegionStore


@pytest.fixture
def store(tmp_path, clock):
    s = RegionStore(tmp_path / "live.sqlite", "region-a", clock)
    for i in range(20):
        s.put_local("obs", "OBS#svc#region-a", f"2026-12-17T10:{i:02d}:00Z", "region-a",
                    {"producer_region": "region-a", "slot_epoch": i, "result": "success"})
    yield s
    s.close()


def test_expected_events_snapshot(store):
    snap = expected_events(store)
    assert snap["count"] == 20 and snap["checkpoint_seq"] == 20 and snap["events_digest"].startswith("sha256:")
    assert expected_events(store)["events_digest"] == snap["events_digest"]


def test_create_backup_writes_meta_and_expected(store, tmp_path, clock):
    meta = create_backup(store, tmp_path / "b", clock)
    assert meta["expected_count"] == 20 and (tmp_path / "b" / meta["backup_file"]).is_file()
    stem = meta["backup_file"].rsplit(".", 1)[0]
    assert len(json.loads((tmp_path / "b" / f"{stem}.expected.json").read_text())) == 20


def test_t16a_rehearsal_passes_and_leaves_original_alone(store, tmp_path, clock):
    before = store.count()
    rep = rehearse(store, tmp_path / "r", clock)
    assert rep["passed"] and rep["expected"] == 20 and rep["restored_rows"] == 20
    assert rep["missing_count"] == rep["mismatched_count"] == 0
    assert rep["readers_switched"] is False and rep["original_unchanged"]
    assert store.count() == before


def test_rehearsal_can_run_twice(store, tmp_path, clock):
    assert rehearse(store, tmp_path / "r", clock)["passed"]
    clock.advance(60)
    assert rehearse(store, tmp_path / "r", clock)["passed"]


def test_rehearsal_timer_is_injectable(store, tmp_path, clock):
    ticks = iter([100.0, 102.5])
    rep = rehearse(store, tmp_path / "r", clock, timer=lambda: next(ticks))
    assert rep["recovery_seconds"] == 2.5


def test_restore_refuses_existing_target(store, tmp_path, clock):
    meta = create_backup(store, tmp_path / "b", clock)
    (tmp_path / "taken.sqlite").write_bytes(b"")
    with pytest.raises(RestoreError):
        restore_backup(meta["path"], tmp_path / "taken.sqlite")


def test_restore_missing_backup(tmp_path):
    with pytest.raises(RestoreError):
        restore_backup(tmp_path / "nope.sqlite", tmp_path / "out.sqlite")


def test_restore_rejects_corrupt_backup(tmp_path):
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
    with pytest.raises((RestoreError, sqlite3.DatabaseError)):
        restore_backup(bad, tmp_path / "out.sqlite")


def test_t16b_missing_row_detected(store, tmp_path, clock):
    meta = create_backup(store, tmp_path / "b", clock)
    conn = sqlite3.connect(meta["path"])
    conn.execute("DELETE FROM events WHERE sk = '2026-12-17T10:05:00Z'")
    conn.commit()
    conn.close()
    from regionpulse.store import compare_restore

    snap = expected_events(store)
    target = restore_backup(meta["path"], tmp_path / "restored.sqlite")
    cmp = compare_restore(store, target, [tuple(e) for e in snap["events"]])
    assert not cmp["passed"] and cmp["missing"] == ["OBS#svc#region-a/2026-12-17T10:05:00Z"]


def test_unavailable_store_cannot_be_backed_up(store, tmp_path, clock):
    store.unavailable = True
    from regionpulse.store import StoreUnavailable

    with pytest.raises(StoreUnavailable):
        rehearse(store, tmp_path / "r", clock)

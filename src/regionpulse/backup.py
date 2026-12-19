"""RP-C016: backup, restore into a NEW store, and read-only comparison.

The local profile uses SQLite's online backup API, which produces a consistent copy while the
store keeps taking writes. A rehearsal:

1. records the expected events (key + payload hash) that exist at the restore point;
2. takes a consistent backup;
3. restores it into a new file (never over the live store, never in place);
4. opens the restored copy read-only and compares exact keys, hashes and counts;
5. leaves the original store untouched and reports the measured recovery time.

A missing or mismatched row fails the rehearsal. Restoring never switches readers: the live
regional API keeps reading its own store. On AWS this maps to DynamoDB PITR restored into a new,
tagged table and compared with a restore-reader role (infra/modules/table, docs/operations.md).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .canonical import canonical_json, digest, utc_iso
from .store import RegionStore, compare_restore


class RestoreError(RuntimeError):
    pass


def expected_events(store: RegionStore, limit: int = 1_000_000) -> dict[str, Any]:
    """Snapshot of every (pk, sk, payload_hash) present right now, plus the checkpoint sequence."""
    with store._lock:  # noqa: SLF001 - same module family, read-only use
        store._check()  # noqa: SLF001
        rows = store._db.execute(  # noqa: SLF001
            "SELECT pk, sk, payload_hash, seq FROM events ORDER BY seq LIMIT ?", (limit,)).fetchall()
    checkpoint = rows[-1][3] if rows else 0
    events = [[pk, sk, h] for pk, sk, h, _ in rows]
    return {"region": store.region, "checkpoint_seq": checkpoint, "count": len(events),
            "events_digest": digest(events), "events": events}


def create_backup(store: RegionStore, dest_dir: str | Path, clock) -> dict[str, Any]:
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = utc_iso(clock.now()).replace(":", "").replace("-", "")
    backup_path = dest_dir / f"{store.region}-{stamp}.sqlite"
    expected = expected_events(store)
    started = time.monotonic()
    store.backup_to(backup_path)
    meta = {"schema_version": 1, "region": store.region, "taken_at": utc_iso(clock.now(), True),
            "backup_file": backup_path.name, "checkpoint_seq": expected["checkpoint_seq"],
            "expected_count": expected["count"], "events_digest": expected["events_digest"],
            "backup_seconds": round(time.monotonic() - started, 4)}
    (dest_dir / f"{backup_path.stem}.expected.json").write_bytes(canonical_json(expected["events"]))
    (dest_dir / f"{backup_path.stem}.meta.json").write_bytes(canonical_json(meta) + b"\n")
    return {**meta, "path": str(backup_path)}


def restore_backup(backup_path: str | Path, target_path: str | Path) -> Path:
    """Copy a backup into a NEW file. Refuses to overwrite anything."""
    src, dst = Path(backup_path), Path(target_path)
    if not src.is_file():
        raise RestoreError(f"backup {src.name} not found")
    if dst.exists():
        raise RestoreError(f"restore target {dst.name} already exists; restores always go to a new store")
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if ok != "ok":
        raise RestoreError(f"backup failed SQLite integrity check: {ok}")
    shutil.copyfile(src, dst)
    return dst


def rehearse(store: RegionStore, workdir: str | Path, clock, timer=time.monotonic) -> dict[str, Any]:
    """Full restore rehearsal (T16A/T16B). Returns a JSON-able report; ``passed`` gates qualification."""
    workdir = Path(workdir)
    started = timer()
    original_before = store.count()
    backup = create_backup(store, workdir / "backups", clock)
    expected = json.loads((workdir / "backups" / f"{Path(backup['path']).stem}.expected.json").read_text())
    target = workdir / "restored" / f"{store.region}-restored.sqlite"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()  # rehearsal scratch area only, never a live store
    try:
        restore_backup(backup["path"], target)
        cmp = compare_restore(store, target, [tuple(e) for e in expected])
        error = None
    except RestoreError as exc:
        cmp = {"expected": len(expected), "missing": [], "mismatched": [], "restored_rows": 0,
               "original_rows": store.count(), "passed": False}
        error = str(exc)
    elapsed = timer() - started
    return {
        "schema_version": 1, "region": store.region, "source_checkpoint_seq": backup["checkpoint_seq"],
        "restore_point": backup["taken_at"], "expected": cmp["expected"], "restored_rows": cmp["restored_rows"],
        "missing": cmp["missing"][:50], "missing_count": len(cmp["missing"]),
        "mismatched": cmp["mismatched"][:50], "mismatched_count": len(cmp["mismatched"]),
        "original_rows_before": original_before, "original_rows_after": cmp["original_rows"],
        "original_unchanged": cmp["original_rows"] >= original_before,
        "readers_switched": False, "recovery_seconds": round(elapsed, 4), "error": error,
        "passed": bool(cmp["passed"]) and error is None,
        "note": "restore goes into a new store and is compared read-only; live readers are never switched",
    }

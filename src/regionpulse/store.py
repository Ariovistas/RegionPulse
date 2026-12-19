"""RP-C004: regional immutable observation store (local SQLite adapter).

Each region owns its streams. A region accepts local writes only for keys it owns, and
replicated rows only through ``apply_replicated``. Rows are create-only: an identical retry is
a replay, the same key with a different payload hash is a conflict and is never overwritten.

The private control table (fault flags, approvals) lives in the same file but is never
replicated. On AWS this maps to a DynamoDB MREC global table plus a regional control table.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .canonical import canonical_json, digest

KINDS = ("obs", "hb", "inc")


class StoreUnavailable(RuntimeError):
    """The local datastore cannot be read. Callers must fail closed (503), never invent status."""


class OwnershipError(PermissionError):
    """A writer tried to write a stream owned by another region."""


class ConflictError(RuntimeError):
    """Same key, different payload. Never last-write-wins."""


@dataclass(frozen=True)
class Row:
    seq: int
    kind: str
    pk: str
    sk: str
    owner_region: str
    body: dict[str, Any]
    payload_hash: str
    origin: str
    recorded_at: float


def payload_hash(body: dict[str, Any]) -> str:
    return digest({k: v for k, v in body.items() if k != "payload_hash"})


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('obs','hb','inc')),
    pk TEXT NOT NULL,
    sk TEXT NOT NULL,
    owner_region TEXT NOT NULL,
    body TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('local','replicated')),
    recorded_at REAL NOT NULL,
    UNIQUE (pk, sk)
);
CREATE INDEX IF NOT EXISTS events_stream ON events (pk, sk DESC);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pk TEXT NOT NULL, sk TEXT NOT NULL,
    existing_hash TEXT NOT NULL, incoming_hash TEXT NOT NULL,
    source TEXT NOT NULL, detected_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class RegionStore:
    def __init__(self, path: str | Path, region: str, clock) -> None:
        self.path = str(path)
        self.region = region
        self.clock = clock
        self.unavailable = False  # test/demo switch: simulates an inaccessible datastore
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self._db.executescript(_SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('sentinel', ?)", (region,))

    # -- helpers -----------------------------------------------------------------------
    def _check(self) -> None:
        if self.unavailable:
            raise StoreUnavailable(f"store for {self.region} is unavailable")

    @staticmethod
    def _row(r: tuple) -> Row:
        return Row(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), r[6], r[7], r[8])

    _COLS = "seq, kind, pk, sk, owner_region, body, payload_hash, origin, recorded_at"

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- writes ------------------------------------------------------------------------
    def _insert(self, kind: str, pk: str, sk: str, owner: str, body: dict, origin: str) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        h = payload_hash(body)
        stored = dict(body, payload_hash=h)
        with self._lock:
            self._check()
            cur = self._db.execute("SELECT payload_hash FROM events WHERE pk=? AND sk=?", (pk, sk))
            existing = cur.fetchone()
            if existing is not None:
                if existing[0] == h:
                    return "replay"
                self._db.execute(
                    "INSERT INTO conflicts (pk, sk, existing_hash, incoming_hash, source, detected_at) VALUES (?,?,?,?,?,?)",
                    (pk, sk, existing[0], h, origin, self.clock.now()),
                )
                raise ConflictError(f"{pk}/{sk}: existing payload differs")
            self._db.execute(
                "INSERT INTO events (kind, pk, sk, owner_region, body, payload_hash, origin, recorded_at) VALUES (?,?,?,?,?,?,?,?)",
                (kind, pk, sk, owner, canonical_json(stored).decode("utf-8"), h, origin, self.clock.now()),
            )
            return "created"

    def bulk_load(self, rows: Iterable[tuple[str, str, str, str, dict, str]]) -> int:
        """Fixture loader for benchmarks and seeded history: (kind, pk, sk, owner, body, origin) in one
        transaction. Create-only like every other write; existing keys are skipped, never overwritten."""
        n = 0
        with self._lock:
            self._check()
            self._db.execute("BEGIN")
            try:
                for kind, pk, sk, owner, body, origin in rows:
                    if kind not in KINDS or origin not in ("local", "replicated"):
                        raise ValueError(f"bad fixture row {kind!r}/{origin!r}")
                    if origin == "local" and owner != self.region:
                        raise OwnershipError(f"{self.region} may not hold a local row owned by {owner}")
                    h = payload_hash(body)
                    cur = self._db.execute(
                        "INSERT OR IGNORE INTO events (kind, pk, sk, owner_region, body, payload_hash, origin, recorded_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (kind, pk, sk, owner, canonical_json(dict(body, payload_hash=h)).decode("utf-8"), h, origin,
                         self.clock.now()))
                    n += cur.rowcount
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return n

    def put_local(self, kind: str, pk: str, sk: str, owner_region: str, body: dict) -> str:
        """Create-only write by this region's own writer. Returns 'created' or 'replay'."""
        if owner_region != self.region or f"#{self.region}" not in pk:
            raise OwnershipError(f"{self.region} may not write stream {pk} owned by {owner_region}")
        return self._insert(kind, pk, sk, owner_region, body, "local")

    def apply_replicated(self, row: Row) -> str:
        """Apply a row shipped from the other region. Returns created/replay/conflict."""
        if row.owner_region == self.region:
            # Our own stream coming back to us: never accept it as a write.
            raise OwnershipError(f"replicated row for {row.pk} claims to be owned by {self.region}")
        body = {k: v for k, v in row.body.items() if k != "payload_hash"}
        if payload_hash(body) != row.payload_hash:
            raise ConflictError(f"{row.pk}/{row.sk}: payload hash does not match body (truncated or tampered)")
        try:
            return self._insert(row.kind, row.pk, row.sk, row.owner_region, body, "replicated")
        except ConflictError:
            return "conflict"

    # -- reads -------------------------------------------------------------------------
    def get(self, pk: str, sk: str) -> Row | None:
        with self._lock:
            self._check()
            r = self._db.execute(f"SELECT {self._COLS} FROM events WHERE pk=? AND sk=?", (pk, sk)).fetchone()
        return self._row(r) if r else None

    def query_stream(self, pk: str, limit: int = 10, before_sk: str | None = None) -> list[Row]:
        """Newest first, bounded. No scans: always keyed by stream."""
        limit = max(1, min(int(limit), 100))
        with self._lock:
            self._check()
            if before_sk is None:
                cur = self._db.execute(
                    f"SELECT {self._COLS} FROM events WHERE pk=? ORDER BY sk DESC LIMIT ?", (pk, limit)
                )
            else:
                cur = self._db.execute(
                    f"SELECT {self._COLS} FROM events WHERE pk=? AND sk<? ORDER BY sk DESC LIMIT ?",
                    (pk, before_sk, limit),
                )
            return [self._row(r) for r in cur.fetchall()]

    def query_prefix(self, kind: str, pk_prefix: str, limit: int = 500) -> list[Row]:
        """Bounded read of all streams under a key prefix (used for the small incident set)."""
        with self._lock:
            self._check()
            cur = self._db.execute(
                f"SELECT {self._COLS} FROM events WHERE kind=? AND pk >= ? AND pk < ? ORDER BY pk, sk LIMIT ?",
                (kind, pk_prefix, pk_prefix + "\uffff", limit),
            )
            return [self._row(r) for r in cur.fetchall()]

    def rows_after(self, seq: int, limit: int = 500) -> list[Row]:
        """Locally written rows after a sequence number, for the replicator."""
        with self._lock:
            self._check()
            cur = self._db.execute(
                f"SELECT {self._COLS} FROM events WHERE seq>? AND origin='local' ORDER BY seq LIMIT ?", (seq, limit)
            )
            return [self._row(r) for r in cur.fetchall()]

    def has_keys(self, keys: Iterable[tuple[str, str]]) -> set[tuple[str, str]]:
        present = set()
        with self._lock:
            self._check()
            for pk, sk in keys:
                if self._db.execute("SELECT 1 FROM events WHERE pk=? AND sk=?", (pk, sk)).fetchone():
                    present.add((pk, sk))
        return present

    def conflicts(self) -> list[dict]:
        with self._lock:
            cur = self._db.execute("SELECT pk, sk, existing_hash, incoming_hash, source, detected_at FROM conflicts ORDER BY id")
            return [dict(zip(("pk", "sk", "existing_hash", "incoming_hash", "source", "detected_at"), r)) for r in cur]

    def read_sentinel(self) -> str:
        with self._lock:
            self._check()
            r = self._db.execute("SELECT value FROM meta WHERE key='sentinel'").fetchone()
        if r is None or r[0] != self.region:
            raise StoreUnavailable("readiness sentinel missing or wrong region")
        return r[0]

    def count(self) -> int:
        with self._lock:
            self._check()
            return self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    # -- private control table (never replicated) --------------------------------------
    def control_get(self, key: str) -> dict | None:
        with self._lock:
            self._check()
            r = self._db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None

    def control_put_if_absent(self, key: str, value: dict) -> bool:
        with self._lock:
            self._check()
            cur = self._db.execute("INSERT OR IGNORE INTO control (key, value) VALUES (?, ?)", (key, json.dumps(value)))
            return cur.rowcount == 1

    def control_delete(self, key: str) -> bool:
        """Independent stop path: works even if the API or controller is gone."""
        with self._lock:
            cur = self._db.execute("DELETE FROM control WHERE key=?", (key,))
            return cur.rowcount == 1

    # -- RP-C016 (light): consistent backup and restore comparison ----------------------
    def backup_to(self, dest: str | Path) -> Path:
        dest = Path(dest)
        if dest.exists():
            raise FileExistsError(f"restore target {dest} already exists; restore always goes to a new file")
        with self._lock:
            target = sqlite3.connect(str(dest))
            try:
                self._db.backup(target)
            finally:
                target.close()
        return dest


def compare_restore(original: RegionStore, restored_path: str | Path, expected: list[tuple[str, str, str]]) -> dict:
    """Check a restored copy holds every expected (pk, sk, payload_hash). Read-only on both sides."""
    copy = sqlite3.connect(f"file:{restored_path}?mode=ro", uri=True)
    try:
        missing, mismatched = [], []
        for pk, sk, h in expected:
            r = copy.execute("SELECT payload_hash FROM events WHERE pk=? AND sk=?", (pk, sk)).fetchone()
            if r is None:
                missing.append(f"{pk}/{sk}")
            elif r[0] != h:
                mismatched.append(f"{pk}/{sk}")
        restored_count = copy.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        copy.close()
    return {
        "expected": len(expected),
        "missing": missing,
        "mismatched": mismatched,
        "restored_rows": restored_count,
        "original_rows": original.count(),
        "passed": not missing and not mismatched,
    }


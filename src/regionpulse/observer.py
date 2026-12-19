"""RP-C013: independent availability observer.

Runs outside the workload and probes each region's own endpoint plus the shared hostname.
Before each request it appends a ``scheduled`` line to an NDJSON journal; the result comes as a
separate line. A scheduled sample with no result (observer killed, line torn) is UNKNOWN when the
journal is read back, never success.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from .canonical import sha256_hex, utc_iso
from .projection import DEGRADED, OPERATIONAL, UNAVAILABLE, UNKNOWN
from .transport import EndpointError, EndpointTimeout, Request

AGGREGATES = {OPERATIONAL, DEGRADED, UNAVAILABLE, UNKNOWN}


def valid_status_body(body: Any, regions: tuple[str, ...]) -> bool:
    return (
        isinstance(body, dict)
        and body.get("schema_version") == 1
        and body.get("served_region") in regions
        and body.get("aggregate") in AGGREGATES
        and isinstance(body.get("services"), list)
        and isinstance(body.get("generated_at"), str)
    )


class Journal:
    def __init__(self, path: str | Path, fsync: bool = True) -> None:
        self.path = Path(path)
        self.fsync = fsync
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a", encoding="utf-8")

    def append(self, record: dict) -> None:
        self._fh.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        self._fh.flush()
        if self.fsync:
            os.fsync(self._fh.fileno())

    def close(self) -> None:
        self._fh.close()


class Observer:
    def __init__(self, manifest, targets: dict[str, object], clock, journal: Journal, run_id: str | None = None) -> None:
        self.manifest = manifest
        self.targets = targets  # e.g. {"direct:region-a": ep, "direct:region-b": ep, "shared": ep}
        self.clock = clock
        self.journal = journal
        self.run_id = run_id or "run-" + uuid.uuid4().hex[:10]
        self.slot = 0
        self._mono0 = clock.monotonic()
        self.last: dict[str, dict] = {}

    def start(self, profile: str) -> None:
        self.journal.append({"type": "run_start", "run_id": self.run_id, "profile": profile,
                             "config_digest": self.manifest.digest, "targets": sorted(self.targets),
                             "cadence_s": self.manifest.observer_period_s, "timeout_s": self.manifest.observer_timeout_s,
                             "t": self.clock.now(), "at": utc_iso(self.clock.now(), True)})

    def finish(self) -> None:
        self.journal.append({"type": "run_end", "run_id": self.run_id, "samples": self.slot, "t": self.clock.now()})

    def sample(self) -> dict[str, dict]:
        slot = self.slot
        self.slot += 1
        results = {}
        for name in sorted(self.targets):
            t = self.clock.now()
            self.journal.append({"type": "scheduled", "slot": slot, "target": name, "t": t})
            results[name] = self._probe(slot, name, self.targets[name])
            self.journal.append(results[name])
        self.last = results
        return results

    def _probe(self, slot: int, name: str, ep) -> dict:
        timeout = self.manifest.observer_timeout_s
        start_m = self.clock.monotonic()
        t = self.clock.now()
        rec: dict[str, Any] = {"type": "result", "slot": slot, "target": name, "t": t, "at": utc_iso(t, True),
                               "http_status": None, "served_region": None, "aggregate": None, "route": None,
                               "body_digest": None, "error": None}
        try:
            resp = ep.request(Request("GET", "/v1/status"), timeout=timeout)
            rec["http_status"] = resp.status
            rec["route"] = resp.headers.get("x-regionpulse-route")
            rec["body_digest"] = "sha256:" + sha256_hex(resp.body)
            body = None
            try:
                body = json.loads(resp.body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                pass
            if resp.status == 200 and valid_status_body(body, self.manifest.regions):
                rec["served_region"] = body["served_region"]
                rec["aggregate"] = body["aggregate"]
                outcome = "success"
            else:
                outcome = "failure"
                rec["error"] = f"http_{resp.status}" if resp.status != 200 else "invalid_body"
        except EndpointTimeout:
            outcome, rec["error"] = "failure", "timeout"
        except EndpointError:
            outcome, rec["error"] = "failure", "connection_failed"
        elapsed = max(0.0, self.clock.monotonic() - start_m)
        if outcome == "success" and elapsed > timeout:
            outcome, rec["error"] = "failure", "late"
        rec["mono_start"] = round(start_m - self._mono0, 6)
        rec["elapsed_ms"] = int(round(elapsed * 1000))
        rec["outcome"] = outcome
        rec["data_fresh"] = outcome == "success" and rec["aggregate"] == OPERATIONAL
        return rec


def read_journal(path: str | Path) -> dict[str, Any]:
    """Read a journal back. Scheduled samples without a result become 'unknown'."""
    raw = Path(path).read_bytes()
    lines = raw.split(b"\n")
    truncated = False
    if lines and lines[-1] == b"":
        lines.pop()
    elif lines:
        truncated = True  # final line has no newline: a torn write
        lines.pop()
    records = []
    for i, line in enumerate(lines):
        try:
            records.append(json.loads(line))
        except ValueError:
            raise ValueError(f"journal line {i + 1} is corrupt") from None
    start = next((r for r in records if r.get("type") == "run_start"), None)
    complete = any(r.get("type") == "run_end" for r in records) and not truncated
    scheduled = [(r["slot"], r["target"], r["t"]) for r in records if r.get("type") == "scheduled"]
    results = {(r["slot"], r["target"]): r for r in records if r.get("type") == "result"}
    samples: dict[str, list[dict]] = {}
    for slot, target, t in scheduled:
        r = results.get((slot, target))
        if r is None:
            samples.setdefault(target, []).append({"slot": slot, "t": t, "outcome": "unknown", "data_fresh": False,
                                                   "aggregate": None, "served_region": None})
        else:
            samples.setdefault(target, []).append(r)
    return {"run": start, "complete": complete, "truncated_final_line": truncated, "samples": samples}

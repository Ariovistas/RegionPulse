"""RP-C012: metrics, structured logs and alert rules.

Three pieces, all standard library:

- ``MetricRegistry``: counters and gauges with a fixed label vocabulary. Label values outside the
  allowlist (an unknown region, an attacker-supplied path, a request id) are folded into ``other``,
  so label cardinality stays bounded no matter what traffic arrives. Exported as Prometheus text
  and as JSON with the same metric names.
- ``StructuredLogger``: JSON lines with run and correlation ids. Keys that name secrets are dropped
  and values that look like credentials, e-mail addresses or IP addresses are redacted before the
  line is written anywhere.
- ``AlertEngine``: rules evaluated against a ``Snapshot`` of the lab. Each alert moves
  ``inactive -> pending -> firing -> resolved``. A rule whose input is missing reports ``no_data``
  explicitly; missing evidence is never treated as healthy.

On AWS the same names map to CloudWatch metrics and alarms (see infra/modules/observability).
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, TextIO

from .canonical import utc_iso

# ---------------------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------------------
LABEL_KEYS = frozenset({"region", "service", "outcome", "route", "code", "link", "scenario", "producer", "kind"})
ROUTES = ("/live", "/ready", "/v1/status", "/v1/incidents", "/v1/services", "/v1/openapi.json", "other")
OUTCOMES = ("ok", "error", "timeout", "bad_body", "replay", "conflict", "created", "skipped")
STATUS_CLASSES = ("2xx", "3xx", "4xx", "5xx")
MAX_SERIES_PER_METRIC = 200


@dataclass
class _Metric:
    name: str
    kind: str  # counter | gauge
    help: str
    labels: tuple[str, ...]
    series: dict[tuple[str, ...], float] = field(default_factory=dict)


class MetricRegistry:
    def __init__(self, allowed_values: dict[str, Iterable[str]] | None = None) -> None:
        self._metrics: dict[str, _Metric] = {}
        self._lock = threading.Lock()
        self.allowed: dict[str, frozenset[str]] = {
            "route": frozenset(ROUTES),
            "outcome": frozenset(OUTCOMES),
            "code": frozenset(STATUS_CLASSES),
        }
        for k, vals in (allowed_values or {}).items():
            self.allowed[k] = frozenset(vals)
        self.dropped_series = 0

    def declare(self, name: str, kind: str, help_text: str, labels: Iterable[str] = ()) -> None:
        labels = tuple(labels)
        if not re.fullmatch(r"regionpulse_[a-z0-9_]+", name):
            raise ValueError(f"bad metric name {name!r}")
        if kind not in ("counter", "gauge"):
            raise ValueError("kind must be counter or gauge")
        bad = set(labels) - LABEL_KEYS
        if bad:
            raise ValueError(f"label keys not in the bounded vocabulary: {sorted(bad)}")
        with self._lock:
            self._metrics.setdefault(name, _Metric(name, kind, help_text, labels))

    def _key(self, m: _Metric, labels: dict[str, str]) -> tuple[str, ...]:
        out = []
        for k in m.labels:
            v = str(labels.get(k, ""))
            allowed = self.allowed.get(k)
            if allowed is not None and v not in allowed:
                v = "other"
            out.append(v)
        return tuple(out)

    def inc(self, name: str, amount: float = 1.0, **labels: str) -> None:
        self._set(name, amount, labels, add=True)

    def set(self, name: str, value: float, **labels: str) -> None:
        self._set(name, value, labels, add=False)

    def _set(self, name: str, value: float, labels: dict, add: bool) -> None:
        with self._lock:
            m = self._metrics[name]
            if add and m.kind != "counter":
                raise ValueError(f"{name} is not a counter")
            key = self._key(m, labels)
            if key not in m.series and len(m.series) >= MAX_SERIES_PER_METRIC:
                self.dropped_series += 1
                return
            m.series[key] = (m.series.get(key, 0.0) + value) if add else float(value)

    def value(self, name: str, **labels: str) -> float | None:
        with self._lock:
            m = self._metrics.get(name)
            if m is None:
                return None
            return m.series.get(self._key(m, labels))

    def total(self, name: str, **match: str) -> float:
        with self._lock:
            m = self._metrics.get(name)
            if m is None:
                return 0.0
            idx = {k: i for i, k in enumerate(m.labels)}
            return sum(v for key, v in m.series.items() if all(key[idx[k]] == val for k, val in match.items()))

    def series_count(self) -> int:
        with self._lock:
            return sum(len(m.series) for m in self._metrics.values())

    def to_json(self) -> dict[str, Any]:
        with self._lock:
            return {
                name: {"type": m.kind, "help": m.help,
                       "series": [{"labels": dict(zip(m.labels, k)), "value": v} for k, v in sorted(m.series.items())]}
                for name, m in sorted(self._metrics.items())
            }

    def to_prometheus(self) -> str:
        lines = []
        with self._lock:
            for name, m in sorted(self._metrics.items()):
                lines.append(f"# HELP {name} {m.help}")
                lines.append(f"# TYPE {name} {m.kind}")
                for key, v in sorted(m.series.items()):
                    lab = ",".join(f'{k}="{_prom_escape(x)}"' for k, x in zip(m.labels, key))
                    lines.append(f"{name}{{{lab}}} {_prom_num(v)}" if lab else f"{name} {_prom_num(v)}")
        return "\n".join(lines) + "\n"


def _prom_escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _prom_num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.6g}"


def status_class(code: int) -> str:
    return f"{code // 100}xx" if 200 <= code < 600 else "5xx"


def route_label(path: str) -> str:
    if path.startswith("/v1/services/"):
        return "/v1/services"
    return path if path in ROUTES else "other"


def standard_registry(regions: Iterable[str], services: Iterable[str]) -> MetricRegistry:
    regions = list(regions)
    links = [f"{a}->{b}" for a in regions for b in regions if a != b]
    reg = MetricRegistry({"region": regions, "producer": regions, "service": services, "link": links,
                          "scenario": ("single-api", "replication-pause", "writer-halt"),
                          "kind": ("obs", "hb", "inc")})
    d = reg.declare
    d("regionpulse_api_requests_total", "counter", "Public API requests by region, route and status class",
      ("region", "route", "code"))
    d("regionpulse_probe_results_total", "counter", "Synthetic probe outcomes written by each regional writer",
      ("region", "service", "outcome"))
    d("regionpulse_writer_slots_total", "counter", "Scheduler invocations handled by each regional writer",
      ("region", "outcome"))
    d("regionpulse_heartbeat_age_seconds", "gauge", "Age of the newest heartbeat from a producer, read in a region",
      ("region", "producer"))
    d("regionpulse_stream_age_seconds", "gauge", "Age of the newest observation per stream, read in a region",
      ("region", "service", "producer"))
    d("regionpulse_stream_fresh", "gauge", "1 if the stream's newest observation is fresh, else 0",
      ("region", "service", "producer"))
    d("regionpulse_replication_pending", "gauge", "Rows waiting in a replication link", ("link",))
    d("regionpulse_replication_paused", "gauge", "1 if a replication link is paused", ("link",))
    d("regionpulse_replication_rows_total", "counter", "Rows applied by a replication link", ("link", "outcome"))
    d("regionpulse_store_conflicts", "gauge", "Same key, different payload rows kept aside in a region", ("region",))
    d("regionpulse_store_rows", "gauge", "Rows in a regional store", ("region",))
    d("regionpulse_region_healthy", "gauge", "Router health-check verdict per region", ("region",))
    d("regionpulse_experiment_active", "gauge", "1 while a lab fault flag is active", ("region", "scenario"))
    d("regionpulse_store_readable", "gauge", "1 if the regional store answers reads", ("region",))
    return reg


# ---------------------------------------------------------------------------------------
# structured logging with redaction
# ---------------------------------------------------------------------------------------
SECRET_KEYS = re.compile(r"(token|secret|password|passwd|authorization|api[_-]?key|credential|cookie|session)", re.I)
REDACTIONS = [
    (re.compile(r"\bA(KIA|SIA)[A-Z0-9]{16}\b"), "[redacted-key-id]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[redacted-email]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[redacted-ip]"),
    (re.compile(r"\b\d{12}\b"), "[redacted-account]"),
    (re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+"), "bearer [redacted]"),
]
MAX_LOG_VALUE = 300


def redact_value(v: Any) -> Any:
    if isinstance(v, str):
        for pattern, repl in REDACTIONS:
            v = pattern.sub(repl, v)
        return v if len(v) <= MAX_LOG_VALUE else v[:MAX_LOG_VALUE] + "...[truncated]"
    if isinstance(v, dict):
        return redact_fields(v)
    if isinstance(v, (list, tuple)):
        return [redact_value(x) for x in v[:50]]
    return v


def redact_fields(fields: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in fields.items():
        if SECRET_KEYS.search(str(k)):
            out[k] = "[redacted]"
        else:
            out[k] = redact_value(v)
    return out


class StructuredLogger:
    def __init__(self, sink: TextIO | None = None, clock=None, run_id: str | None = None, keep: int = 500) -> None:
        self.sink = sink
        self.clock = clock
        self.run_id = run_id
        self.records: list[dict[str, Any]] = []
        self.keep = keep
        self._lock = threading.Lock()

    def log(self, event: str, level: str = "info", **fields: Any) -> dict[str, Any]:
        rec = {"level": level, "event": event, **redact_fields(fields)}
        if self.clock is not None:
            rec["at"] = utc_iso(self.clock.now(), millis=True)
        if self.run_id:
            rec["run_id"] = self.run_id
        with self._lock:
            self.records.append(rec)
            if len(self.records) > self.keep:
                del self.records[: len(self.records) - self.keep]
            if self.sink is not None:
                self.sink.write(json.dumps(rec, sort_keys=True) + "\n")
                self.sink.flush()
        return rec


# ---------------------------------------------------------------------------------------
# alerts
# ---------------------------------------------------------------------------------------
@dataclass
class Snapshot:
    """What the alert rules can see at one moment. ``None`` means the input is missing."""

    t: float
    probe_period_s: int
    stale_after_s: int
    heartbeat_age: dict[tuple[str, str], float | None]  # (reading region, producer) -> age
    stream_fresh: dict[tuple[str, str, str], bool | None]  # (region, service, producer)
    region_healthy: dict[str, bool | None]
    store_readable: dict[str, bool]
    api_5xx_ratio: dict[str, float | None]  # recent window, per region
    replication: dict[str, dict[str, Any]]  # link -> {"pending": int, "paused": bool}
    conflicts: dict[str, int]
    active_faults: list[dict[str, Any]]


@dataclass
class AlertRule:
    name: str
    severity: str
    summary: str
    runbook: str
    for_s: int
    evaluate: Callable[[Snapshot], dict[str, Any]]  # key -> {"firing": bool | None, "detail": str}


def _writer_missing(s: Snapshot) -> dict[str, Any]:
    out = {}
    limit = 2 * s.probe_period_s + 5
    for (region, producer), age in s.heartbeat_age.items():
        if region != producer:
            continue  # own heartbeat only: the remote one is a replication question
        if age is None:
            out[producer] = {"firing": None, "detail": "no heartbeat has ever been read"}
        else:
            out[producer] = {"firing": age > limit,
                             "detail": f"newest heartbeat from writer-{producer} is {int(age)}s old (limit {limit}s). "
                                       "Missing data, not proof that the API is down."}
    return out


def _region_not_ready(s: Snapshot) -> dict[str, Any]:
    return {r: {"firing": None if h is None else not h,
                "detail": "router health checks mark this region unhealthy" if h is False else "healthy"}
            for r, h in s.region_healthy.items()}


def _store_unreadable(s: Snapshot) -> dict[str, Any]:
    return {r: {"firing": not ok, "detail": "local store does not answer reads" if not ok else "readable"}
            for r, ok in s.store_readable.items()}


def _api_errors(s: Snapshot) -> dict[str, Any]:
    out = {}
    for r, ratio in s.api_5xx_ratio.items():
        if ratio is None:
            out[r] = {"firing": None, "detail": "no public API requests in the window"}
        else:
            out[r] = {"firing": ratio >= 0.2, "detail": f"{ratio * 100:.0f}% of recent public requests answered 5xx"}
    return out


def _stale_remote(s: Snapshot) -> dict[str, Any]:
    out = {}
    for (region, service, producer), fresh in s.stream_fresh.items():
        if region == producer:
            continue
        key = f"{region}<-{producer}"
        cur = out.setdefault(key, {"firing": False, "detail": "", "_stale": []})
        if fresh is None:
            cur["_stale"].append(f"{service} (no data)")
        elif not fresh:
            cur["_stale"].append(service)
    for key, cur in out.items():
        stale = cur.pop("_stale")
        cur["firing"] = bool(stale)
        cur["detail"] = (f"{key.split('<-')[0]} sees stale or missing data from {key.split('<-')[1]}: "
                         + ", ".join(stale)) if stale else "fresh"
    return out


def _replication_backlog(s: Snapshot) -> dict[str, Any]:
    return {link: {"firing": bool(v.get("paused")) or v.get("pending", 0) > 50,
                   "detail": ("paused" if v.get("paused") else "running") + f", {v.get('pending', 0)} rows waiting"}
            for link, v in s.replication.items()}


def _conflicts(s: Snapshot) -> dict[str, Any]:
    return {r: {"firing": n > 0, "detail": f"{n} conflicting rows kept aside"} for r, n in s.conflicts.items()}


def _experiment(s: Snapshot) -> dict[str, Any]:
    out = {"lab": {"firing": bool(s.active_faults),
                   "detail": "; ".join(f"{f['scenario']} on {f['region']} until {utc_iso(f['expires_at'])}"
                                       for f in s.active_faults) or "no lab fault active"}}
    return out


DEFAULT_RULES = [
    AlertRule("WriterHeartbeatMissing", "warning", "A regional writer stopped producing heartbeats",
              "docs/operations.md#writer-heartbeat-missing", 0, _writer_missing),
    AlertRule("RegionNotReady", "critical", "Router health checks exclude a region",
              "docs/operations.md#region-not-ready", 0, _region_not_ready),
    AlertRule("StoreUnreadable", "critical", "A regional store cannot be read",
              "docs/operations.md#store-unreadable", 0, _store_unreadable),
    AlertRule("PublicApiErrors", "warning", "A region answers a high share of public requests with 5xx",
              "docs/operations.md#public-api-errors", 10, _api_errors),
    AlertRule("RemoteDataStale", "warning", "A region shows the other region's streams as stale",
              "docs/operations.md#remote-data-stale", 30, _stale_remote),
    AlertRule("ReplicationBacklog", "warning", "Replication is paused or has a backlog",
              "docs/operations.md#replication-backlog", 0, _replication_backlog),
    AlertRule("StoreConflicts", "critical", "Conflicting payloads for an existing key were received",
              "docs/operations.md#store-conflicts", 0, _conflicts),
    AlertRule("LabExperimentActive", "info", "A bounded lab fault is active",
              "docs/operations.md#lab-experiment-active", 0, _experiment),
]


class AlertEngine:
    def __init__(self, rules: list[AlertRule] | None = None) -> None:
        self.rules = rules or DEFAULT_RULES
        self.state: dict[tuple[str, str], dict[str, Any]] = {}
        self.history: list[dict[str, Any]] = []

    def evaluate(self, snap: Snapshot) -> list[dict[str, Any]]:
        for rule in self.rules:
            for key, res in rule.evaluate(snap).items():
                sid = (rule.name, key)
                st = self.state.setdefault(sid, {"alert": rule.name, "key": key, "severity": rule.severity,
                                                 "summary": rule.summary, "runbook": rule.runbook,
                                                 "state": "inactive", "since": snap.t, "detail": ""})
                st["detail"] = res["detail"]
                firing = res["firing"]
                prev = st["state"]
                if firing is None:
                    new = "no_data"
                elif firing:
                    if prev in ("pending", "firing"):
                        new = "firing" if (prev == "firing" or snap.t - st["since"] >= rule.for_s) else "pending"
                    else:
                        new = "firing" if rule.for_s == 0 else "pending"
                else:
                    new = "resolved" if prev in ("firing", "resolved") else "inactive"
                if new != prev:
                    if not (prev == "pending" and new == "firing"):
                        st["since"] = snap.t
                    st["state"] = new
                    self.history.append({"t": snap.t, "at": utc_iso(snap.t), "alert": rule.name, "key": key,
                                         "from": prev, "to": new, "detail": res["detail"]})
        return self.active()

    def active(self) -> list[dict[str, Any]]:
        order = {"critical": 0, "warning": 1, "info": 2}
        return sorted((dict(s) for s in self.state.values() if s["state"] in ("pending", "firing", "no_data")),
                      key=lambda s: (order.get(s["severity"], 9), s["alert"], s["key"]))

    def all(self) -> list[dict[str, Any]]:
        return [dict(s) for _, s in sorted(self.state.items())]

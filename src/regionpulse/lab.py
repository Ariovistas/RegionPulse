"""Wiring for the local two-region lab, plus the simulated (deterministic) demo scenario.

``Lab`` builds two regions (store, writer, synthetic services, public API, operator API),
two replication links, the shared-hostname router, an experiment controller and an observer.
In the simulated demo every component is called in-process on a ``SimClock`` advanced one
second at a time, so a 20-minute scenario runs in a couple of seconds and is repeatable.
"""

from __future__ import annotations

import json
import secrets
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import __version__
from .api import OperatorApp, RegionApp
from .backup import rehearse
from .canonical import canonical_json, utc_iso
from .clock import SimClock
from .evidence import EVIDENCE_SCHEMA, compute_metrics, export_csv, write_bundle
from .experiment import SCENARIOS, ExperimentController
from .monitoring import AlertEngine, Snapshot, StructuredLogger, redact_value, standard_registry
from .observer import Journal, Observer
from .probe import RegionalWriter, SyntheticRouter, SyntheticService
from .projection import hb_pk, project_store
from .replicator import ReplicationLink
from .router import HealthRouter
from .store import RegionStore, StoreUnavailable
from .transport import InProcessEndpoint, Request

STORE_BACKENDS = ("sqlite", "dynamodb-fake")


def make_store(backend: str, region: str, workdir: Path, clock):
    """sqlite: the default local store. dynamodb-fake: the DynamoDB adapter on the in-memory fake client,
    so the same lab exercises the AWS code path offline."""
    if backend == "sqlite":
        return RegionStore(workdir / f"{region}.sqlite", region, clock)
    if backend == "dynamodb-fake":
        from .aws.dynamo import DynamoStore
        from .aws.fake_dynamo import FakeDynamoClient

        return DynamoStore.create_local(FakeDynamoClient(region), region, clock)
    raise ValueError(f"unknown store backend {backend!r}; choose one of {STORE_BACKENDS}")


class Lab:
    def __init__(self, manifest, workdir: str | Path, clock, replication_delay_s: float = 2.0,
                 fsync: bool = False, run_id: str | None = None,
                 endpoint_factory: Callable[[str, Any], Any] | None = None, store_backend: str = "sqlite") -> None:
        self.manifest = manifest
        self.clock = clock
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        make_ep = endpoint_factory or (lambda name, handler: InProcessEndpoint(name, handler))
        self.operator_token = secrets.token_urlsafe(24)
        self.metrics = standard_registry(manifest.regions, manifest.services)
        self.logger = StructuredLogger(clock=clock, run_id=run_id)
        self.alerts = AlertEngine()
        self.stores: dict[str, RegionStore] = {}
        self.synthetic: dict[str, dict[str, SyntheticService]] = {}
        self.synthetic_eps = {}
        self.writers: dict[str, RegionalWriter] = {}
        self.apps: dict[str, RegionApp] = {}
        self.operators: dict[str, OperatorApp] = {}
        self.api_eps = {}
        for region in manifest.regions:
            store = make_store(store_backend, region, self.workdir, clock)
            self.stores[region] = store
            services = {s: SyntheticService(s) for s in manifest.services}
            self.synthetic[region] = services
            self.synthetic_eps[region] = make_ep(f"synthetic:{region}", SyntheticRouter(services).handle)
            self.writers[region] = RegionalWriter(region, manifest, store, self.synthetic_eps[region], clock)
            self.writers[region].metrics = self.metrics
            self.apps[region] = RegionApp(region, manifest, store, clock)
            self.apps[region].metrics = self.metrics
            self.apps[region].logger = self.logger
            self.operators[region] = OperatorApp(region, manifest, store, clock, self.operator_token)
            self.api_eps[region] = make_ep(f"direct:{region}", self.apps[region].handle)
        a, b = manifest.regions
        self.links = {
            a: ReplicationLink(self.stores[a], self.stores[b], clock, replication_delay_s),
            b: ReplicationLink(self.stores[b], self.stores[a], clock, replication_delay_s),
        }
        self.router = HealthRouter([(r, self.api_eps[r]) for r in manifest.regions], clock,
                                   manifest.health_check_period_s, manifest.health_failure_threshold,
                                   manifest.dns_answer_ttl_s, timeout_s=manifest.observer_timeout_s)
        self.shared_ep = make_ep("shared", self.router.handle)
        self.controller = ExperimentController(manifest, self.stores, clock)
        self.journal = Journal(self.workdir / "journal.ndjson", fsync=fsync)
        targets = {f"direct:{r}": self.api_eps[r] for r in manifest.regions}
        targets["shared"] = self.shared_ep
        self.observer = Observer(manifest, targets, clock, self.journal, run_id)
        self.acks: dict[str, list[dict]] = {r: [] for r in manifest.regions}
        self.marker_checks: list[dict] = []
        self.lab_events: list[dict] = []  # non-experiment lab changes, e.g. a synthetic service fault
        self.started_t = clock.now()
        self._buckets: dict[str, int] = {}

    # -- one step of the lab loop (every simulated or real second) ----------------------
    def _due(self, name: str, period: int) -> bool:
        bucket = int(self.clock.now() // period)
        if self._buckets.get(name) == bucket:
            return False
        self._buckets[name] = bucket
        return True

    def tick(self, observe: bool = True) -> None:
        m = self.manifest
        if self._due("writers", m.probe_period_s):
            for region, w in self.writers.items():
                for ack in w.run_slot():
                    if "marker_id" in ack:
                        self.acks[region].append({"marker_id": ack["marker_id"], "acked_at": ack["acked_at"],
                                                  "status": ack["status"]})
        for link in self.links.values():
            link.poll()
        if self._due("health", m.health_check_period_s):
            self.router.check_once()
        if observe and self._due("observer", m.observer_period_s):
            self.observer.sample()
        for exp in self.controller.runs.values():
            if self.controller.expire_if_due(exp):
                self.logger.log("experiment_expired", experiment_id=exp.experiment_id, scenario=exp.scenario,
                                region=exp.target_region)
        if self._due("alerts", m.health_check_period_s):
            self.evaluate_alerts()

    # -- RP-C012: monitoring ---------------------------------------------------------------
    def snapshot(self) -> Snapshot:
        m = self.manifest
        now = self.clock.now()
        hb_age: dict = {}
        stream_fresh: dict = {}
        readable: dict = {}
        conflicts: dict = {}
        faults = []
        for region, store in self.stores.items():
            try:
                store.read_sentinel()
                readable[region] = True
            except StoreUnavailable:
                readable[region] = False
            for producer in m.regions:
                try:
                    rows = store.query_stream(hb_pk(producer), limit=1)
                    hb_age[(region, producer)] = (now - rows[0].body["slot_epoch"]) if rows else None
                except StoreUnavailable:
                    hb_age[(region, producer)] = None
            try:
                proj = project_store(m, store, now)
                for svc in proj["services"]:
                    for st in svc["streams"]:
                        fresh = {"FRESH": True, "STALE": False}.get(st["state"])
                        stream_fresh[(region, svc["service"], st["producer_region"])] = fresh
            except StoreUnavailable:
                for svc in m.services:
                    for producer in m.regions:
                        stream_fresh[(region, svc, producer)] = None
            conflicts[region] = len(store.conflicts())
            for scenario, key in SCENARIOS.items():
                try:
                    flag = store.control_get(key)
                except StoreUnavailable:
                    flag = None
                if flag and now < flag["expires_at"]:
                    faults.append({"scenario": scenario, "region": region, "expires_at": flag["expires_at"],
                                   "experiment_id": flag.get("experiment_id")})
        healthy = {r: (None if h["last_check"] is None else h["healthy"]) for r, h in self.router.health.items()}
        replication = {link.name: {"pending": link.pending, "paused": link.paused()} for link in self.links.values()}
        return Snapshot(t=now, probe_period_s=m.probe_period_s, stale_after_s=m.stale_after_s, heartbeat_age=hb_age,
                        stream_fresh=stream_fresh, region_healthy=healthy, store_readable=readable,
                        api_5xx_ratio={r: app.error_ratio(60.0) for r, app in self.apps.items()},
                        replication=replication, conflicts=conflicts, active_faults=faults)

    def collect_metrics(self, snap: Snapshot | None = None) -> Snapshot:
        snap = snap or self.snapshot()
        reg = self.metrics
        for (region, producer), age in snap.heartbeat_age.items():
            if age is not None:
                reg.set("regionpulse_heartbeat_age_seconds", age, region=region, producer=producer)
        for (region, svc, producer), fresh in snap.stream_fresh.items():
            reg.set("regionpulse_stream_fresh", 1 if fresh else 0, region=region, service=svc, producer=producer)
        for region, ok in snap.store_readable.items():
            reg.set("regionpulse_store_readable", 1 if ok else 0, region=region)
            reg.set("regionpulse_store_conflicts", snap.conflicts[region], region=region)
            try:
                reg.set("regionpulse_store_rows", self.stores[region].count(), region=region)
            except StoreUnavailable:
                pass
        for region, h in snap.region_healthy.items():
            if h is not None:
                reg.set("regionpulse_region_healthy", 1 if h else 0, region=region)
        for link in self.links.values():
            reg.set("regionpulse_replication_pending", link.pending, link=link.name)
            reg.set("regionpulse_replication_paused", 1 if link.paused() else 0, link=link.name)
            for outcome, key in (("created", "delivered"), ("replay", "replayed"), ("conflict", "conflicts")):
                reg.set("regionpulse_replication_rows_total", link.stats[key], link=link.name, outcome=outcome)
        for region in self.stores:
            for scenario in SCENARIOS:
                active = any(f["region"] == region and f["scenario"] == scenario for f in snap.active_faults)
                reg.set("regionpulse_experiment_active", 1 if active else 0, region=region, scenario=scenario)
        return snap

    def evaluate_alerts(self) -> list[dict]:
        snap = self.collect_metrics()
        before = len(self.alerts.history)
        active = self.alerts.evaluate(snap)
        for change in self.alerts.history[before:]:
            self.logger.log("alert_transition", level="warning" if change["to"] == "firing" else "info", **change)
        return active

    def check_markers(self, label: str, producer: str) -> dict:
        dest = self.manifest.other_region(producer)
        acks = [a for a in self.acks[producer] if a["status"] in ("created", "replay")]
        keys = [(hb_pk(producer), a["marker_id"].split(":", 1)[1]) for a in acks]
        present_keys = self.stores[dest].has_keys(keys)
        present = [f"{producer}:{sk}" for _, sk in sorted(present_keys)]
        check = {"label": label, "t": self.clock.now(), "producer_region": producer, "destination_region": dest,
                 "expected": [a["marker_id"] for a in acks], "present": present}
        self.marker_checks.append(check)
        return check

    def publish_incident(self, region: str, **payload) -> tuple[int, dict]:
        req = Request("POST", "/operator/v1/incidents", headers={"x-regionpulse-operator": self.operator_token},
                      body=json.dumps({"owner_region": region, **payload}).encode())
        resp = self.operators[region].handle(req)
        return resp.status, resp.json()

    def close(self) -> None:
        self.journal.close()
        for s in self.stores.values():
            s.close()

    # -- evidence ------------------------------------------------------------------------
    def export_bundle(self, out: str | Path, mode: str, snapshots: list[dict],
                      extra: dict[str, Any] | None = None, sign_key: bytes | None = None) -> tuple[Path, dict]:
        self.observer.finish()
        self.journal.close()
        self.collect_metrics()
        extras = {"alerts.json": {"history": self.alerts.history, "final": self.alerts.all()},
                  "monitoring.json": {"metrics": self.metrics.to_json(), "log_tail": self.logger.records[-200:]},
                  "routing.json": {"log": self.router.log, "final_health": self.router.health}}
        extras.update(extra or {})
        return export_run(out, self.manifest, self.observer.run_id, mode, self.started_t, self.clock.now(),
                          self.workdir / "journal.ndjson", [e.to_json() for e in self.controller.runs.values()],
                          {"acks": self.acks, "checks": self.marker_checks}, snapshots, self.lab_events,
                          extras=extras, sign_key=sign_key)


def export_run(out: str | Path, manifest, run_id: str, mode: str, started_t: float, ended_t: float,
               journal_path: Path, experiments: list[dict], markers: dict, snapshots: list[dict],
               lab_events: list[dict] | None = None, extras: dict[str, Any] | None = None,
               sign_key: bytes | None = None) -> tuple[Path, dict]:
    run = {"run_id": run_id, "profile": manifest.profile, "mode": mode, "config_digest": manifest.digest,
           "lab_events": lab_events or [], "regions": list(manifest.regions), "started_t": started_t, "ended_t": ended_t,
           "observer_period_s": manifest.observer_period_s, "sustained_successes": manifest.sustained_successes,
           "evidence_schema": EVIDENCE_SCHEMA, "software_version": __version__}
    files = {
        "run.json": canonical_json(run),
        "manifest.json": canonical_json(manifest.raw),
        "journal.ndjson": Path(journal_path).read_bytes(),
        "experiments.json": canonical_json(experiments),
        "markers.json": canonical_json(markers),
        "snapshots.json": canonical_json(snapshots),
    }
    for name, obj in (extras or {}).items():
        files[name] = canonical_json(redact_value(obj))
    d = write_bundle(out, files, run)
    metrics = compute_metrics(d)
    files["metrics.json"] = canonical_json(metrics)  # derived, but covered by the bundle hashes too
    files.update(export_csv(metrics, run))
    write_bundle(out, files, run, sign_key=sign_key)
    return d, metrics


class BrowserModel:
    """What the status page does (mirrors web/status-model.js): keep the last good snapshot
    in memory, and mark it STALE with its age when a refresh fails. Never fabricate cards."""

    def __init__(self) -> None:
        self.snapshot: dict | None = None
        self.fetched_at: float | None = None
        self.last_error: str | None = None

    def apply(self, now: float, ok: bool, body: dict | None, error: str | None = None) -> dict:
        if ok and body is not None:
            self.snapshot, self.fetched_at, self.last_error = body, now, None
        else:
            self.last_error = error or "request failed"
        if self.snapshot is None:
            return {"view": "UNAVAILABLE", "detail": f"no snapshot yet ({self.last_error}); no service cards shown"}
        age = int(now - self.fetched_at)
        if self.last_error:
            return {"view": "STALE", "detail": f"showing snapshot from {self.snapshot['served_region']} "
                                               f"{age}s old, marked stale ({self.last_error})"}
        return {"view": self.snapshot["aggregate"], "detail": f"served by {self.snapshot['served_region']}"}


def run_demo(manifest, out_dir: str | Path, log: Callable[[str], None] = print,
             sign_key: bytes | None = None, store_backend: str = "sqlite") -> dict:
    """The scripted, deterministic lab scenario behind ``regionpulse demo``."""
    start = 1_797_465_600 + 10 * 3600  # 2026-12-17T10:00:00Z
    clock = SimClock(start)
    out = Path(out_dir)
    work = out / "_work"
    if work.exists():
        shutil.rmtree(work)
    lab = Lab(manifest, work, clock, replication_delay_s=2.0, run_id="demo-run-001", store_backend=store_backend)
    a, b = manifest.regions
    lab.observer.start("local")
    browser = BrowserModel()
    snapshots: list[dict] = []
    exps: dict[str, Any] = {}

    def rel() -> int:
        return int(clock.now() - start)

    def say(msg: str) -> None:
        log(f"[{utc_iso(clock.now())} +{rel():>4}s] {msg}")

    def run_exp(scenario: str, region: str, duration: int) -> None:
        exp = lab.controller.draft(scenario, region, duration)
        approval = lab.controller.approve(exp, "operator-1")
        act = lab.controller.start(exp, approval["digest"])
        exps[exp.experiment_id] = exp
        say(f"{exp.experiment_id} {scenario} on {region} for {duration}s, expires on its own at "
            f"{utc_iso(act['expires_at'])} (approval {approval['digest'][:19]}...)")

    def finish(exp_id: str) -> None:
        exp = exps[exp_id]
        if exp.scenario == "single-api":
            last = lab.observer.last.get(f"direct:{exp.target_region}", {})
            recovered = last.get("outcome") == "success"
        elif exp.scenario == "writer-halt":
            last = lab.observer.last.get(f"direct:{exp.target_region}", {})
            recovered = bool(last.get("data_fresh"))
        else:
            last = lab.observer.last.get(f"direct:{manifest.other_region(exp.target_region)}", {})
            recovered = bool(last.get("data_fresh"))
        lab.controller.complete(exp, recovered=recovered,
                                note="observer saw valid, fresh answers again" if recovered else "not recovered")
        say(f"{exp_id} {exp.state}")

    def synthetic_fault(region: str, service: str, mode: str) -> None:
        lab.synthetic[region][service].set_mode(mode)
        label = f"synthetic {service} in {region}: {mode}"
        lab.lab_events.append({"t": clock.now(), "label": label})
        say(f"lab event: {label}" + (" (the service itself fails; not an API fault)" if mode != "ok" else ""))

    script: dict[int, Callable[[], None]] = {
        0: lambda: say("baseline: both regions healthy, replication on (2s delay)"),
        300: lambda: run_exp("single-api", a, 120),
        310: lambda: say("incident INC-2026-001 opened in {}: HTTP {}".format(a, lab.publish_incident(
            a, incident_id="INC-2026-001", event_id="evt-0001", kind="open", actor="operator-1",
            approval_ref="APR-1", message="We are running a planned failover test on one region.")[0])),
        420: lambda: say(f"{a} API fault expired on its own (no controller action needed)"),
        480: lambda: (say("incident INC-2026-001 resolved: HTTP {}".format(lab.publish_incident(
            a, incident_id="INC-2026-001", event_id="evt-0002", kind="resolved", previous_event_id="evt-0001",
            actor="operator-1", approval_ref="APR-1", message="Failover test finished.")[0])), finish("EXP-001")),
        600: lambda: run_exp("replication-pause", a, 240),
        840: lambda: (say(f"replication from {a} resumes; marker check at the moment of recovery"),
                      _report_markers(lab, a, "at recovery", say)),
        900: lambda: (_report_markers(lab, a, "after 60s reconciliation", say), finish("EXP-002")),
        960: lambda: synthetic_fault(b, "search-api", "error"),
        1080: lambda: synthetic_fault(b, "search-api", "ok"),
        1140: lambda: run_exp("writer-halt", b, 240),
        1380: lambda: say(f"{b} writer scheduler restarts on its own; its heartbeat resumes"),
        1500: lambda: finish("EXP-003"),
        1530: lambda: restore_step(),
    }
    restore: dict[str, Any] = {}

    def restore_step() -> None:
        if store_backend != "sqlite":
            say(f"restore rehearsal skipped: the {store_backend} store restores with DynamoDB point-in-time "
                "recovery on AWS, which this offline run cannot exercise")
            return
        report = rehearse(lab.stores[a], work / "restore", clock, timer=clock.now)
        restore.update(report)
        say(f"restore rehearsal for {a}: {'PASSED' if report['passed'] else 'FAILED'} - "
            f"{report['expected']} expected events, {report['missing_count']} missing, "
            f"{report['mismatched_count']} mismatched; readers switched: no (rehearsal only)")

    end = 1560
    last_view = None
    last_direct: dict[str, str | None] = {}
    while rel() <= end:
        if rel() in script:
            script[rel()]()
        lab.tick()
        for target in (f"direct:{a}", f"direct:{b}"):
            r = lab.observer.last.get(target)
            if r and r["t"] == clock.now():
                shown = r["aggregate"] if r["outcome"] == "success" else f"request failed ({r['error']})"
                if shown != last_direct.get(target):
                    if target in last_direct:
                        say(f"{target} now answers: {shown}")
                    last_direct[target] = shown
        if rel() % 30 == 0:
            r = lab.observer.last.get("shared")
            ok = bool(r) and r["outcome"] == "success"
            body = None
            if ok:
                body = {"served_region": r["served_region"], "aggregate": r["aggregate"]}
            view = browser.apply(clock.now(), ok, body, None if ok else (r or {}).get("error"))
            snapshots.append({"t": clock.now(), "at": utc_iso(clock.now()), **view})
            if view["view"] != last_view:
                say(f"browser on shared hostname: {view['view']} - {view['detail']}")
                last_view = view["view"]
        clock.advance(1)
    bundle, metrics = lab.export_bundle(out / "bundle", "simulation (in-process, simulated clock)", snapshots,
                                        extra={"restore.json": restore} if restore else None, sign_key=sign_key)
    lab.close()
    shutil.rmtree(work)
    return {"bundle": bundle, "metrics": metrics, "router_log": lab.router.log}


def _report_markers(lab: Lab, producer: str, label: str, say) -> None:
    check = lab.check_markers(label, producer)
    acked = len([x for x in lab.acks[producer] if x["status"] in ("created", "replay")])
    missing = acked - len(check["present"])
    say(f"marker check ({label}): {producer} -> {check['destination_region']}: "
        f"{acked} acknowledged, {missing} not yet visible")

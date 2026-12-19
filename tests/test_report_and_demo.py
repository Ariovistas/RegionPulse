"""End-to-end demo on both store backends, the HTML report and the qualification gate table (G01-G12)."""
import json

import pytest
from conftest import TEST_KEY

from regionpulse.config import default_local_manifest
from regionpulse.evidence import compute_metrics, summarise
from regionpulse.lab import STORE_BACKENDS, run_demo
from regionpulse.report import gate_status, render_report, write_report

QUIET = {"log": lambda *a, **k: None}


def test_demo_bundle_has_every_artifact(demo_run):
    names = set(json.loads((demo_run["bundle"] / "bundle.json").read_text())["files"])
    assert {"journal.ndjson", "metrics.json", "alerts.json", "restore.json", "availability.csv", "recovery.csv",
            "markers.csv", "monitoring.json", "routing.json", "run.json", "manifest.json"} <= names


def test_demo_runs_three_scenarios(demo_run):
    m = compute_metrics(demo_run["bundle"])
    assert [e["scenario"] for e in m["experiments"]] == ["single-api", "replication-pause", "writer-halt"]


def test_single_api_recovers_on_shared_hostname_first(demo_run):
    rows = {(r["experiment_id"], r["target"]): r for r in summarise(compute_metrics(demo_run["bundle"]))}
    shared, direct = rows[("EXP-001", "shared")], rows[("EXP-001", "direct:region-a")]
    assert shared["outcome"] == direct["outcome"] == "recovered"
    assert shared["upper_s"] < direct["upper_s"]  # failover answers before the region itself returns


def test_replication_pause_invisible_on_shared_hostname(demo_run):
    rows = {(r["experiment_id"], r["target"]): r for r in summarise(compute_metrics(demo_run["bundle"]))}
    assert rows[("EXP-002", "shared")]["outcome"] == "no_observed_outage"


def test_writer_halt_measured_as_freshness(demo_run):
    rows = [r for r in summarise(compute_metrics(demo_run["bundle"])) if r["experiment_id"] == "EXP-003"]
    assert rows and all(r["measure"] == "freshness" for r in rows)


def test_restore_rehearsal_in_demo(demo_run):
    rep = json.loads((demo_run["bundle"] / "restore.json").read_text())
    assert rep["passed"] and rep["expected"] > 100 and rep["readers_switched"] is False


def test_alert_history_shows_fire_and_resolve(demo_run):
    hist = json.loads((demo_run["bundle"] / "alerts.json").read_text())["history"]
    assert any(h["to"] == "firing" for h in hist) and any(h["to"] == "resolved" for h in hist)
    assert not any(h["alert"] == "RemoteDataStale" and h["to"] == "firing" and h["t"] < 60 for h in hist)


def gates(info):
    return {g["gate"]: g["status"] for g in info["gates"]}


def test_report_gates_are_honest(demo_run, tmp_path):
    path, info = write_report(demo_run["bundle"], tmp_path / "r.html", key=TEST_KEY)
    g = gates(info)
    assert all(g[f"G0{i}"] == "pass" for i in range(1, 10))
    assert g["G10"] == "local only" and g["G11"] == g["G12"] == "not run"
    html = path.read_text()
    assert "<script" not in html and "Qualification gates" in html and "valid" in html


def test_report_escapes_untrusted_text(tmp_path, demo_run):
    import shutil

    b = tmp_path / "b"
    shutil.copytree(demo_run["bundle"], b)
    html, _ = render_report(b)
    assert "<img" not in html and "javascript:" not in html


def test_gate_status_fails_on_bad_integrity():
    metrics = {"experiments": [], "rpo_checks": [], "formula": "S/(S+F)", "journal_complete": False}
    g = {r["gate"]: r["status"] for r in gate_status({"ok": False, "problems": ["x"]}, metrics, {})}
    assert g["G02"] == "fail" and g["G09"] == "fail" and g["G04"] == "not run" and g["G07"] == "not run"


@pytest.mark.parametrize("backend", STORE_BACKENDS)
def test_demo_backends_agree(tmp_path, backend):
    res = run_demo(default_local_manifest(), tmp_path / backend, store_backend=backend, **QUIET)
    rows = sorted((r["experiment_id"], r["target"], r["outcome"], r["lower_s"], r["upper_s"])
                  for r in summarise(compute_metrics(res["bundle"])))
    baseline = run_demo(default_local_manifest(), tmp_path / f"{backend}-again", store_backend="sqlite", **QUIET)
    again = sorted((r["experiment_id"], r["target"], r["outcome"], r["lower_s"], r["upper_s"])
                   for r in summarise(compute_metrics(baseline["bundle"])))
    assert rows == again


def test_demo_is_deterministic(tmp_path):
    a = run_demo(default_local_manifest(), tmp_path / "a", **QUIET)
    b = run_demo(default_local_manifest(), tmp_path / "b", **QUIET)
    # Results are byte-identical; the raw journal differs only in body hashes of error replies,
    # which carry a random correlation id by design.
    for name in ("metrics.json", "recovery.csv", "availability.csv", "markers.csv"):
        assert (a["bundle"] / name).read_bytes() == (b["bundle"] / name).read_bytes(), name
    ja = [json.loads(x) for x in (a["bundle"] / "journal.ndjson").read_text().splitlines()]
    jb = [json.loads(x) for x in (b["bundle"] / "journal.ndjson").read_text().splitlines()]
    strip = [{k: v for k, v in r.items() if k != "body_digest"} for r in ja]
    assert strip == [{k: v for k, v in r.items() if k != "body_digest"} for r in jb]


def test_unknown_backend_refused(tmp_path):
    with pytest.raises(ValueError):
        run_demo(default_local_manifest(), tmp_path, store_backend="postgres", **QUIET)

import json

import pytest
from conftest import run_for

from regionpulse.evidence import BundleError, compute_metrics, verify_bundle, write_bundle
from regionpulse.observer import read_journal
from regionpulse.report import write_report


def test_t13a_observer_writes_scheduled_before_result(lab, tmp_path):
    run_for(lab, 12)
    lines = [json.loads(x) for x in (lab.workdir / "journal.ndjson").read_text().splitlines()]
    assert lines[0]["type"] == "run_start"
    first = [x for x in lines if x.get("slot") == 0]
    assert [x["type"] for x in first if x["target"] == "shared"] == ["scheduled", "result"]
    j = read_journal(lab.workdir / "journal.ndjson")
    assert set(j["samples"]) == {"direct:region-a", "direct:region-b", "shared"}
    assert all(s["outcome"] == "success" for s in j["samples"]["shared"])


def test_t13b_torn_final_line_and_unfinished_sample(tmp_path):
    p = tmp_path / "j.ndjson"
    rows = [{"type": "run_start", "run_id": "r"},
            {"type": "scheduled", "slot": 0, "target": "shared", "t": 1},
            {"type": "result", "slot": 0, "target": "shared", "t": 1, "outcome": "success"},
            {"type": "scheduled", "slot": 1, "target": "shared", "t": 6}]
    p.write_text("\n".join(json.dumps(r) for r in rows) + '\n{"type": "res')
    j = read_journal(p)
    assert j["truncated_final_line"] and not j["complete"]
    assert [s["outcome"] for s in j["samples"]["shared"]] == ["success", "unknown"]
    p.write_text(json.dumps(rows[0]) + "\nnot json\n" + json.dumps(rows[1]) + "\n")
    with pytest.raises(ValueError):
        read_journal(p)


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    from regionpulse.config import default_local_manifest
    from regionpulse.lab import run_demo

    out = tmp_path_factory.mktemp("demo")
    lines = []
    result = run_demo(default_local_manifest(), out, log=lines.append)
    return out, result, lines


def test_demo_end_to_end(demo):
    out, result, lines = demo
    m = result["metrics"]
    assert verify_bundle(out / "bundle")["ok"]
    exp1 = {e["experiment_id"]: e for e in m["experiments"]}["EXP-001"]["intervals"]
    assert exp1["direct:region-a"]["outcome"] == "recovered"
    assert exp1["shared"]["outcome"] == "recovered"
    # the shared hostname recovered faster than the region that went down
    assert exp1["shared"]["upper_s"] < exp1["direct:region-a"]["upper_s"]
    assert m["targets"]["direct:region-b"]["F"] == 0
    rpo = m["rpo_checks"]
    assert rpo[-1]["missing"] == [] and any(c["missing"] for c in rpo)
    assert any("STALE" in x for x in lines) and any("OPERATIONAL" in x for x in lines)


def test_t18a_metrics_recompute_from_bundle_alone(demo, tmp_path):
    out, result, _ = demo
    assert compute_metrics(out / "bundle") == result["metrics"]
    report, info = write_report(out / "bundle", tmp_path / "report.html")
    assert info["metrics_match"]
    html = report.read_text()
    assert "not qualified" in html.lower() and "<script" not in html


def test_t18b_tampered_bundle_is_rejected(demo, tmp_path):
    import shutil

    out, *_ = demo
    copy = tmp_path / "b"
    shutil.copytree(out / "bundle", copy)
    with (copy / "journal.ndjson").open("a") as f:
        f.write('{"type": "result"}\n')
    v = verify_bundle(copy)
    assert not v["ok"] and any("hash mismatch" in p for p in v["problems"])
    bad = json.loads((copy / "bundle.json").read_text())
    bad["files"]["../escape.txt"] = {"sha256": "0", "bytes": 1}
    (copy / "bundle.json").write_text(json.dumps(bad))
    with pytest.raises(BundleError):
        verify_bundle(copy)
    with pytest.raises(BundleError):
        write_bundle(tmp_path / "w", {"../x": b"1"}, {"run_id": "r", "profile": "local"})


def test_demo_makes_no_network_connections(monkeypatch, tmp_path):
    import socket

    from regionpulse.config import default_local_manifest
    from regionpulse.lab import run_demo

    def refuse(*a, **k):
        raise AssertionError("demo tried to open a socket")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    run_demo(default_local_manifest(), tmp_path, log=lambda _: None)

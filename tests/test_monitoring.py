"""RP-C012 monitoring: bounded metrics, redacted structured logs and alert state machines (T12A-T12C)."""
import io
import json

import pytest

from regionpulse.monitoring import (
    DEFAULT_RULES,
    MAX_SERIES_PER_METRIC,
    AlertEngine,
    AlertRule,
    MetricRegistry,
    Snapshot,
    StructuredLogger,
    redact_fields,
    redact_value,
    route_label,
    standard_registry,
    status_class,
)

REGIONS = ["region-a", "region-b"]
SERVICES = ["checkout-api", "search-api"]


def reg():
    return standard_registry(REGIONS, SERVICES)


def test_counter_and_gauge():
    r = reg()
    r.inc("regionpulse_api_requests_total", region="region-a", route="/v1/status", code="2xx")
    r.inc("regionpulse_api_requests_total", 2, region="region-a", route="/v1/status", code="2xx")
    r.set("regionpulse_store_rows", 7, region="region-a")
    r.set("regionpulse_store_rows", 9, region="region-a")
    assert r.value("regionpulse_api_requests_total", region="region-a", route="/v1/status", code="2xx") == 3
    assert r.value("regionpulse_store_rows", region="region-a") == 9


def test_gauge_cannot_be_incremented():
    with pytest.raises(ValueError):
        reg().inc("regionpulse_store_rows", region="region-a")


def test_t12c_unknown_label_values_collapse_to_other():
    r = reg()
    for i in range(50):
        r.inc("regionpulse_api_requests_total", region=f"attacker-{i}", route="/x", code="2xx")
    assert r.value("regionpulse_api_requests_total", region="other", route="other", code="2xx") == 50
    assert r.series_count() == 1


@pytest.mark.parametrize("name", ["bad", "regionpulse_Bad", "other_metric"])
def test_metric_names_are_namespaced(name):
    with pytest.raises(ValueError):
        MetricRegistry().declare(name, "counter", "x")


def test_label_keys_are_a_closed_vocabulary():
    with pytest.raises(ValueError):
        MetricRegistry().declare("regionpulse_x", "counter", "x", ("user_id",))
    with pytest.raises(ValueError):
        MetricRegistry().declare("regionpulse_x", "histogram", "x")


def test_builtin_labels_are_bounded_by_default():
    r = MetricRegistry()
    r.declare("regionpulse_x", "counter", "x", ("code",))
    for i in range(500):
        r.inc("regionpulse_x", code=str(i))
    assert r.series_count() == 1 and r.value("regionpulse_x", code="other") == 500


def test_series_cap_drops_new_series():
    r = MetricRegistry()
    r.declare("regionpulse_x", "counter", "x", ("service",))  # no allow-list given for service here
    for i in range(MAX_SERIES_PER_METRIC + 10):
        r.inc("regionpulse_x", service=str(i))
    assert r.series_count() == MAX_SERIES_PER_METRIC and r.dropped_series == 10


def test_total_sums_matching_series():
    r = reg()
    for region in REGIONS:
        r.inc("regionpulse_probe_results_total", region=region, service="checkout-api", outcome="ok")
    r.inc("regionpulse_probe_results_total", region="region-a", service="checkout-api", outcome="error")
    assert r.total("regionpulse_probe_results_total", outcome="ok") == 2
    assert r.total("regionpulse_probe_results_total", region="region-a") == 2
    assert r.total("regionpulse_nope") == 0


def test_prometheus_exposition_format():
    r = reg()
    r.inc("regionpulse_api_requests_total", region="region-a", route="/v1/status", code="2xx")
    text = r.to_prometheus()
    assert "# TYPE regionpulse_api_requests_total counter" in text
    assert 'regionpulse_api_requests_total{region="region-a",route="/v1/status",code="2xx"} 1' in text
    assert text.endswith("\n")


def test_prometheus_escapes_label_values():
    r = MetricRegistry()
    r.declare("regionpulse_x", "gauge", "x", ("service",))
    r.set("regionpulse_x", 1.5, service='a"b\\c\nd')
    assert 'service="a\\"b\\\\c\\nd"} 1.5' in r.to_prometheus()


def test_to_json_shape():
    r = reg()
    r.set("regionpulse_store_rows", 3, region="region-b")
    j = r.to_json()["regionpulse_store_rows"]
    assert j["type"] == "gauge" and j["series"] == [{"labels": {"region": "region-b"}, "value": 3.0}]


@pytest.mark.parametrize("code,cls", [(200, "2xx"), (304, "3xx"), (404, "4xx"), (503, "5xx"), (0, "5xx"), (700, "5xx")])
def test_status_class(code, cls):
    assert status_class(code) == cls


@pytest.mark.parametrize("path,label", [("/v1/status", "/v1/status"), ("/v1/services/checkout-api/history", "/v1/services"),
                                        ("/admin?x=1", "other"), ("/", "other")])
def test_route_label(path, label):
    assert route_label(path) == label


FAKE_KEY_ID = "AKIA" + "Z" * 16  # built at runtime: a fake, non-functional key id shape


@pytest.mark.parametrize("raw,expect", [
    (f"key {FAKE_KEY_ID} leaked", "[redacted-key-id]"),
    ("mail ops@example.com now", "[redacted-email]"),
    ("from 203.0.113.9", "[redacted-ip]"),
    ("acct 000000000000", "[redacted-account]"),
    ("Authorization: Bearer abc.def", "bearer [redacted]"),
])
def test_t12c_value_redaction(raw, expect):
    out = redact_value(raw)
    assert expect in out


@pytest.mark.parametrize("key", ["token", "operator_token", "Password", "api_key", "API-KEY", "cookie", "session_id",
                                 "aws_credential"])
def test_secret_keys_redacted(key):
    assert redact_fields({key: "anything"})[key] == "[redacted]"


def test_long_values_truncated_and_nested_redacted():
    out = redact_fields({"note": "x" * 1000, "nested": {"password": "p", "who": "a@example.com"}, "list": ["1.2.3.4"]})
    assert out["note"].endswith("...[truncated]") and len(out["note"]) < 400
    assert out["nested"] == {"password": "[redacted]", "who": "[redacted-email]"}
    assert out["list"] == ["[redacted-ip]"]


def test_structured_logger_writes_ndjson(clock):
    sink = io.StringIO()
    log = StructuredLogger(sink, clock, run_id="r1", keep=3)
    for i in range(5):
        log.log("tick", n=i, token="should-not-appear")
    lines = [json.loads(x) for x in sink.getvalue().splitlines()]
    assert len(lines) == 5 and lines[0]["run_id"] == "r1" and lines[0]["at"].endswith("Z")
    assert all(x["token"] == "[redacted]" for x in lines)
    assert [r["n"] for r in log.records] == [2, 3, 4]


def snap(t, **over):
    base = dict(t=t, probe_period_s=60, stale_after_s=180,
                heartbeat_age={("region-a", "region-a"): 10.0, ("region-b", "region-b"): 10.0,
                               ("region-a", "region-b"): 10.0},
                stream_fresh={("region-a", "checkout-api", "region-b"): True},
                region_healthy={"region-a": True, "region-b": True},
                store_readable={"region-a": True, "region-b": True},
                api_5xx_ratio={"region-a": 0.0, "region-b": None},
                replication={"region-a->region-b": {"pending": 0, "paused": False}},
                conflicts={"region-a": 0, "region-b": 0}, active_faults=[])
    base.update(over)
    return Snapshot(**base)


def states(engine):
    return {(s["alert"], s["key"]): s["state"] for s in engine.all()}


def test_quiet_snapshot_fires_nothing():
    e = AlertEngine()
    active = e.evaluate(snap(0))
    assert [a for a in active if a["state"] == "firing"] == []
    assert states(e)[("PublicApiErrors", "region-b")] == "no_data"


def test_t12a_immediate_rule_fires_and_resolves():
    e = AlertEngine()
    e.evaluate(snap(0))
    e.evaluate(snap(5, region_healthy={"region-a": False, "region-b": True}))
    assert states(e)[("RegionNotReady", "region-a")] == "firing"
    e.evaluate(snap(10))
    assert states(e)[("RegionNotReady", "region-a")] == "resolved"
    hist = [(h["from"], h["to"]) for h in e.history if h["alert"] == "RegionNotReady" and h["key"] == "region-a"]
    assert hist == [("inactive", "firing"), ("firing", "resolved")]


def test_for_duration_goes_pending_then_firing():
    e = AlertEngine()
    bad = {"region-a": 0.5, "region-b": None}
    e.evaluate(snap(0, api_5xx_ratio=bad))
    assert states(e)[("PublicApiErrors", "region-a")] == "pending"
    e.evaluate(snap(5, api_5xx_ratio=bad))
    assert states(e)[("PublicApiErrors", "region-a")] == "pending"
    e.evaluate(snap(10, api_5xx_ratio=bad))
    assert states(e)[("PublicApiErrors", "region-a")] == "firing"


def test_pending_that_clears_never_fires():
    e = AlertEngine()
    e.evaluate(snap(0, api_5xx_ratio={"region-a": 0.9, "region-b": None}))
    e.evaluate(snap(3))
    assert states(e)[("PublicApiErrors", "region-a")] == "inactive"
    assert not any(h["to"] == "firing" for h in e.history if h["alert"] == "PublicApiErrors")


def test_remote_stale_waits_30s():
    e = AlertEngine()
    stale = {("region-a", "checkout-api", "region-b"): False}
    e.evaluate(snap(0, stream_fresh=stale))
    e.evaluate(snap(29, stream_fresh=stale))
    assert states(e)[("RemoteDataStale", "region-a<-region-b")] == "pending"
    e.evaluate(snap(30, stream_fresh=stale))
    assert states(e)[("RemoteDataStale", "region-a<-region-b")] == "firing"


def test_own_stream_not_counted_as_remote():
    e = AlertEngine()
    e.evaluate(snap(0, stream_fresh={("region-a", "checkout-api", "region-a"): False}))
    assert not any(a == "RemoteDataStale" for a, _ in states(e))


def test_t12b_writer_missing_uses_two_periods_plus_slack():
    e = AlertEngine()
    e.evaluate(snap(0, heartbeat_age={("region-a", "region-a"): 125.0}))
    assert states(e)[("WriterHeartbeatMissing", "region-a")] == "inactive"
    e.evaluate(snap(1, heartbeat_age={("region-a", "region-a"): 126.0}))
    assert states(e)[("WriterHeartbeatMissing", "region-a")] == "firing"


def test_writer_never_seen_is_no_data():
    e = AlertEngine()
    e.evaluate(snap(0, heartbeat_age={("region-a", "region-a"): None}))
    assert states(e)[("WriterHeartbeatMissing", "region-a")] == "no_data"


def test_replication_backlog_and_pause():
    e = AlertEngine()
    e.evaluate(snap(0, replication={"region-a->region-b": {"pending": 51, "paused": False},
                                    "region-b->region-a": {"pending": 0, "paused": True}}))
    s = states(e)
    assert s[("ReplicationBacklog", "region-a->region-b")] == "firing"
    assert s[("ReplicationBacklog", "region-b->region-a")] == "firing"


def test_conflicts_and_unreadable_store_are_critical():
    e = AlertEngine()
    active = e.evaluate(snap(0, conflicts={"region-a": 2, "region-b": 0},
                             store_readable={"region-a": True, "region-b": False}))
    firing = [a for a in active if a["state"] == "firing"]
    assert {a["alert"] for a in firing} == {"StoreConflicts", "StoreUnreadable"}
    assert all(a["severity"] == "critical" for a in firing)


def test_lab_experiment_alert_names_scenario(clock):
    e = AlertEngine()
    e.evaluate(snap(0, active_faults=[{"scenario": "single-api", "region": "region-b", "expires_at": clock.now() + 60}]))
    lab = [a for a in e.all() if a["alert"] == "LabExperimentActive"][0]
    assert lab["state"] == "firing" and "single-api on region-b" in lab["detail"]


def test_active_sorted_by_severity():
    e = AlertEngine()
    active = e.evaluate(snap(0, conflicts={"region-a": 1, "region-b": 0},
                             active_faults=[{"scenario": "single-api", "region": "region-a", "expires_at": 60}]))
    sev = [a["severity"] for a in active if a["state"] == "firing"]
    assert sev == sorted(sev, key=["critical", "warning", "info"].index)


def test_every_rule_has_runbook_anchor():
    import re
    from pathlib import Path

    ops = (Path(__file__).parent.parent / "docs" / "operations.md").read_text()
    anchors = set(re.findall(r'<a id="([a-z-]+)"></a>', ops))
    for rule in DEFAULT_RULES:
        assert isinstance(rule, AlertRule)
        assert rule.runbook.split("#")[1] in anchors, rule.runbook

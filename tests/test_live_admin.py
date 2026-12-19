"""Live stack operator API and console: origin checks, token, experiment workflow, metrics, restore (RP-C012/C014)."""
import json

import pytest

from regionpulse.live import CONSOLE_CSP
from regionpulse.transport import Request


def admin(stack, method, path, body=None, token=True, headers=None):
    h = {"host": f"127.0.0.1:{stack.manifest.local_ports['admin']}"}
    if token:
        h["x-regionpulse-operator"] = stack.lab.operator_token
    h.update(headers or {})
    raw = json.dumps(body).encode() if body is not None else b""
    return stack.admin(Request(method, path, {}, h, raw))


def test_seeded_history_loaded(live_stack):
    assert sum(live_stack.seeded.values()) > 0
    for region in live_stack.manifest.regions:
        assert live_stack.lab.stores[region].count() >= live_stack.seeded[region]


@pytest.mark.parametrize("path", ["/console", "/console/", "/static/console.js", "/static/console.css"])
def test_console_served_without_token_with_csp(live_stack, path):
    r = admin(live_stack, "GET", path, token=False)
    assert r.status == 200 and r.headers["content-security-policy"] == CONSOLE_CSP
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"


def test_console_has_no_inline_script(live_stack):
    html = admin(live_stack, "GET", "/console", token=False).body.decode()
    assert "<script src=" in html and "<script>" not in html and "onclick=" not in html


@pytest.mark.parametrize("path", ["/operator/v1/overview", "/operator/v1/alerts", "/operator/v1/metrics",
                                  "/operator/v1/logs", "/operator/v1/routing", "/operator/v1/experiments"])
def test_operator_routes_need_token(live_stack, path):
    assert admin(live_stack, "GET", path, token=False).status == 403
    assert admin(live_stack, "GET", path, headers={"x-regionpulse-operator": "wrong"}).status == 403
    assert admin(live_stack, "GET", path).status == 200


@pytest.mark.parametrize("hdr", [{"host": "evil.example:80"}, {"origin": "http://evil.example"},
                                 {"origin": "null"}])
def test_dns_rebinding_and_cross_origin_refused(live_stack, hdr):
    r = admin(live_stack, "GET", "/operator/v1/overview", headers=hdr)
    assert r.status == 403 and json.loads(r.body)["type"].endswith(":bad-origin")


def test_localhost_origin_allowed(live_stack):
    port = live_stack.manifest.local_ports["admin"]
    r = admin(live_stack, "GET", "/operator/v1/overview",
              headers={"host": f"localhost:{port}", "origin": f"http://localhost:{port}"})
    assert r.status == 200


def test_overview_shape(live_stack):
    ov = json.loads(admin(live_stack, "GET", "/operator/v1/overview").body)
    assert ov["profile"] == "local" and ov["router_answer"] in live_stack.manifest.regions
    assert {r["region"] for r in ov["regions"]} == set(live_stack.manifest.regions)
    assert set(ov["scenarios"]) == {"single-api", "replication-pause", "writer-halt"}


def test_prometheus_metrics_endpoint(live_stack):
    r = admin(live_stack, "GET", "/operator/v1/metrics")
    text = r.body.decode()
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert "# TYPE regionpulse_store_rows gauge" in text and 'regionpulse_store_rows{region="region-a"}' in text


def test_metrics_json_and_logs(live_stack):
    assert "regionpulse_store_rows" in json.loads(admin(live_stack, "GET", "/operator/v1/metrics.json").body)
    assert "records" in json.loads(admin(live_stack, "GET", "/operator/v1/logs").body)


def test_draft_approve_start_stop_workflow(live_stack):
    r = admin(live_stack, "POST", "/operator/v1/experiments/draft",
              {"scenario": "single-api", "target_region": "region-b", "duration_s": 30})
    exp = json.loads(r.body)
    assert r.status == 201 and exp["state"] == "DRAFT"
    eid = exp["experiment_id"]
    bad = admin(live_stack, "POST", f"/operator/v1/experiments/{eid}/start", {"approval_digest": "sha256:" + "0" * 64})
    assert bad.status == 409
    appr = json.loads(admin(live_stack, "POST", f"/operator/v1/experiments/{eid}/approve", {"approver": "tester"}).body)
    digest = appr["approval"]["digest"]
    started = admin(live_stack, "POST", f"/operator/v1/experiments/{eid}/start", {"approval_digest": digest})
    assert started.status == 200 and json.loads(started.body)["state"] == "RUNNING"
    alerts = json.loads(admin(live_stack, "GET", "/operator/v1/overview").body)["active_faults"]
    assert alerts and alerts[0]["scenario"] == "single-api"
    stopped = admin(live_stack, "POST", f"/operator/v1/experiments/{eid}/stop")
    assert stopped.status == 200 and json.loads(stopped.body)["state"] != "RUNNING"


def test_draft_refuses_over_long_experiment(live_stack):
    r = admin(live_stack, "POST", "/operator/v1/experiments/draft",
              {"scenario": "single-api", "target_region": "region-a", "duration_s": 10_000})
    assert r.status == 409


def test_unknown_experiment_404(live_stack):
    assert admin(live_stack, "POST", "/operator/v1/experiments/EXP-999/approve", {}).status == 404


def test_bad_json_body(live_stack):
    h = {"host": f"127.0.0.1:{live_stack.manifest.local_ports['admin']}",
         "x-regionpulse-operator": live_stack.lab.operator_token}
    r = live_stack.admin(Request("POST", "/operator/v1/experiments/draft", {}, h, b"{nope"))
    assert r.status == 400


def test_restore_rehearsal_route(live_stack):
    r = admin(live_stack, "POST", "/operator/v1/restore/rehearse", {"region": "region-a"})
    rep = json.loads(r.body)
    assert r.status == 200 and rep["passed"] and rep["readers_switched"] is False
    assert admin(live_stack, "POST", "/operator/v1/restore/rehearse", {"region": "nowhere"}).status == 400


def test_faults_clear_and_unknown_route(live_stack):
    assert admin(live_stack, "POST", "/operator/v1/faults/clear", {}).status == 200
    assert admin(live_stack, "GET", "/operator/v1/nothing-here").status == 404


def test_public_history_over_real_http(live_stack):
    import urllib.request

    port = live_stack.manifest.local_ports["router"]
    svc = live_stack.manifest.services[0]
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/services/{svc}/history?limit=5", timeout=5) as r:
        body = json.loads(r.read())
    assert body["service"] == svc and any(s["slots"] for s in body["streams"])


def test_router_sends_each_framing_header_once(live_stack):
    import http.client

    port = live_stack.manifest.local_ports["router"]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/v1/status")
    resp = conn.getresponse()
    names = [k.lower() for k, _ in resp.getheaders()]
    body = resp.read()
    conn.close()
    for name in ("content-length", "server", "date"):
        assert names.count(name) == 1, (name, names)
    assert int(resp.getheader("content-length")) == len(body)
    assert resp.getheader("x-correlation-id")

import json

from conftest import run_for

from regionpulse.api import API_FAULT_KEY, decode_cursor, encode_cursor
from regionpulse.transport import Request


def get(app, path, **query):
    return app.handle(Request("GET", path, {k: str(v) for k, v in query.items()}))


def test_t07a_ready_fails_when_local_store_is_gone_but_live_stays_up(lab):
    app = lab.apps["region-a"]
    lab.stores["region-a"].unavailable = True
    assert get(app, "/ready").status == 503
    assert get(app, "/live").status == 200
    r = get(app, "/v1/status")
    assert r.status == 503 and r.headers["content-type"] == "application/problem+json"
    assert "Traceback" not in r.body.decode()


def test_t07b_remote_delay_keeps_ready_and_shows_uncertainty(lab):
    lab.links["region-a"].manual_pause = True
    run_for(lab, 400)
    app = lab.apps["region-b"]
    assert get(app, "/ready").status == 200
    body = get(app, "/v1/status").json()
    assert body["aggregate"] == "UNKNOWN"


def test_t07c_lab_fault_expires_without_any_controller(lab):
    run_for(lab, 61)
    store = lab.stores["region-a"]
    store.control_put_if_absent(API_FAULT_KEY, {"experiment_id": "EXP-x", "expires_at": lab.clock.now() + 20})
    app = lab.apps["region-a"]
    assert get(app, "/ready").status == 503 and get(app, "/v1/status").status == 503
    lab.clock.advance(20)
    assert get(app, "/ready").status == 200 and get(app, "/v1/status").status == 200


def test_t09a_status_contract(lab, manifest):
    run_for(lab, 61)
    r = get(lab.apps["region-b"], "/v1/status")
    assert r.status == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert set(body) == {"schema_version", "served_region", "generated_at", "config_digest", "aggregate",
                         "stale_after_s", "services"}
    assert body["config_digest"] == manifest.digest and body["aggregate"] == "OPERATIONAL"
    assert set(body["services"][0]["observations"][0]) == {"producer_region", "state", "effective", "result",
                                                           "slot", "age_s"}


def test_t09c_private_diagnostics_never_leave(lab):
    lab.synthetic["region-a"]["checkout-api"].set_mode("error")
    run_for(lab, 61)
    raw = get(lab.apps["region-a"], "/v1/status").body.decode()
    assert "http_503" not in raw and "diagnostic" not in raw and "duration_ms" not in raw
    assert "DEGRADED" in raw


def test_t09b_bad_queries_are_typed_errors(lab):
    app = lab.apps["region-a"]
    assert get(app, "/v1/status", x=1).status == 400
    assert get(app, "/v1/incidents", limit=101).status == 400
    assert get(app, "/v1/incidents", limit="ten").status == 400
    assert get(app, "/v1/incidents", cursor="%%%not-base64").status == 400
    assert get(app, "/v1/incidents", state="open", cursor=encode_cursor(("a", "b", "c"), "all")).status == 400
    assert get(app, "/v1/incidents", sort="desc").status == 400
    assert app.handle(Request("POST", "/v1/status")).status == 405
    assert get(app, "/admin").status == 404
    assert decode_cursor("x" * 600, "all") is None


def test_incident_pagination(lab):
    for i in range(5):
        lab.clock.advance(1)
        status, _ = lab.publish_incident("region-a", incident_id=f"INC-{i}", event_id=f"evt-{i:04d}", kind="open",
                                         message=f"notice {i}", actor="operator-1", approval_ref="APR")
        assert status == 201
    app = lab.apps["region-a"]
    page1 = get(app, "/v1/incidents", limit=2).json()
    assert [i["incident_id"] for i in page1["incidents"]] == ["INC-4", "INC-3"]
    page2 = get(app, "/v1/incidents", limit=2, cursor=page1["next_cursor"]).json()
    assert [i["incident_id"] for i in page2["incidents"]] == ["INC-2", "INC-1"]
    page3 = get(app, "/v1/incidents", limit=2, cursor=page2["next_cursor"]).json()
    assert [i["incident_id"] for i in page3["incidents"]] == ["INC-0"] and page3["next_cursor"] is None
    raw = json.dumps(page1)
    assert "operator-1" not in raw and "APR" not in raw  # actor and approval stay private

"""RP-C010 service history API and the published OpenAPI document."""
import json

import pytest
from conftest import run_for

from regionpulse.api import HISTORY_MAX, decode_cursor, encode_cursor
from regionpulse.transport import Request

SVC = "checkout-api"


def get(lab, path, query=None, region="region-a"):
    return lab.apps[region].handle(Request("GET", path, query or {}))


@pytest.fixture
def busy_lab(lab):
    run_for(lab, 300)
    return lab


def test_history_lists_both_producers(busy_lab):
    r = get(busy_lab, f"/v1/services/{SVC}/history")
    body = r.json()
    assert r.status == 200 and body["service"] == SVC and body["schema_version"] == 1
    assert [s["producer_region"] for s in body["streams"]] == ["region-a", "region-b"]
    assert all(s["slots"] for s in body["streams"])


def test_history_slots_newest_first_and_bounded(busy_lab):
    body = get(busy_lab, f"/v1/services/{SVC}/history", {"region": "region-a", "limit": "3"}).json()
    slots = body["streams"][0]["slots"]
    assert len(slots) == 3 and [s["slot"] for s in slots] == sorted((s["slot"] for s in slots), reverse=True)
    assert all(set(s) == {"slot", "result", "ok", "age_s"} for s in slots)


def test_history_cursor_pages_back(busy_lab):
    first = get(busy_lab, f"/v1/services/{SVC}/history", {"region": "region-a", "limit": "2"}).json()["streams"][0]
    assert first["next_cursor"]
    second = get(busy_lab, f"/v1/services/{SVC}/history",
                 {"region": "region-a", "limit": "2", "cursor": first["next_cursor"]}).json()["streams"][0]
    assert second["slots"] and second["slots"][0]["slot"] < first["slots"][-1]["slot"]


def test_history_cursor_bound_to_region(busy_lab):
    first = get(busy_lab, f"/v1/services/{SVC}/history", {"region": "region-a", "limit": "2"}).json()["streams"][0]
    r = get(busy_lab, f"/v1/services/{SVC}/history", {"region": "region-b", "limit": "2", "cursor": first["next_cursor"]})
    assert r.status == 400 and r.json()["type"].endswith(":bad-cursor")


@pytest.mark.parametrize("query,code", [
    ({"limit": "0"}, "bad-query"), ({"limit": str(HISTORY_MAX + 1)}, "bad-query"), ({"limit": "x"}, "bad-query"),
    ({"region": "region-z"}, "bad-query"), ({"debug": "1"}, "bad-query"), ({"cursor": "abc"}, "bad-cursor"),
    ({"region": "region-a", "cursor": "!!!"}, "bad-cursor"),
])
def test_history_rejects_bad_queries(busy_lab, query, code):
    r = get(busy_lab, f"/v1/services/{SVC}/history", query)
    assert r.status == 400 and r.json()["type"] == f"urn:regionpulse:problem:{code}" and r.headers["content-type"].startswith("application/problem")


@pytest.mark.parametrize("path", ["/v1/services/UPPER/history", "/v1/services/a/history", "/v1/services/../history",
                                  f"/v1/services/{'x' * 40}/history"])
def test_history_path_validation(busy_lab, path):
    assert get(busy_lab, path).status == 404


def test_unknown_service_is_404(busy_lab):
    r = get(busy_lab, "/v1/services/never-seen/history")
    assert r.status == 404 and r.json()["type"].endswith(":unknown-service")


def test_history_is_get_only(busy_lab):
    r = busy_lab.apps["region-a"].handle(Request("POST", f"/v1/services/{SVC}/history"))
    assert r.status == 405


def test_history_reports_trailing_gap_when_writer_stops(busy_lab):
    lab = busy_lab
    exp = lab.controller.draft("writer-halt", "region-b", 180)
    lab.controller.start(exp, lab.controller.approve(exp, "test")["digest"])
    run_for(lab, 150)
    body = get(lab, f"/v1/services/{SVC}/history", {"region": "region-b"}).json()
    gaps = body["streams"][0]["gaps"]
    assert gaps and gaps[0]["missing_slots"] >= 1


def test_history_unavailable_during_single_api_fault(busy_lab):
    lab = busy_lab
    exp = lab.controller.draft("single-api", "region-a", 60)
    lab.controller.start(exp, lab.controller.approve(exp, "test")["digest"])
    assert get(lab, f"/v1/services/{SVC}/history").status == 503
    assert get(lab, f"/v1/services/{SVC}/history", region="region-b").status == 200


def test_cursor_codec_round_trip_and_tamper():
    c = encode_cursor(("2026-12-17T10:00:00Z", "", ""), "history:svc:region-a")
    assert decode_cursor(c, "history:svc:region-a") == ("2026-12-17T10:00:00Z", "", "")
    assert decode_cursor(c, "history:svc:region-b") is None
    assert decode_cursor("x" * 600, "history:svc:region-a") is None
    bad = encode_cursor(("not-a-time", "", ""), "history:svc:region-a")
    assert decode_cursor(bad, "history:svc:region-a") is None


def test_openapi_served_and_lists_routes(lab):
    r = get(lab, "/v1/openapi.json")
    doc = json.loads(r.body)
    assert r.status == 200 and doc["openapi"].startswith("3.1")
    assert {"/live", "/ready", "/v1/status", "/v1/incidents", "/v1/services/{service}/history"} <= set(doc["paths"])


def test_openapi_is_read_only():
    from importlib import resources

    doc = json.loads(resources.files("regionpulse").joinpath("openapi.json").read_text())
    methods = {m for p in doc["paths"].values() for m in p if m in ("get", "post", "put", "patch", "delete")}
    assert methods == {"get"}
    for name in ("Problem", "Status", "History"):
        assert name in doc["components"]["schemas"]


def test_openapi_history_limit_matches_code():
    from importlib import resources

    doc = json.loads(resources.files("regionpulse").joinpath("openapi.json").read_text())
    params = doc["paths"]["/v1/services/{service}/history"]["get"]["parameters"]
    limit = next(p for p in params if p["name"] == "limit")
    assert limit["schema"]["maximum"] == HISTORY_MAX


def test_openapi_incident_limit_matches_code(busy_lab):
    from importlib import resources

    doc = json.loads(resources.files("regionpulse").joinpath("openapi.json").read_text())
    params = doc["paths"]["/v1/incidents"]["get"]["parameters"]
    top = next(p for p in params if p["name"] == "limit")["schema"]["maximum"]
    app = busy_lab.apps["region-a"]
    assert app.handle(Request("GET", "/v1/incidents", {"limit": str(top)})).status == 200
    assert app.handle(Request("GET", "/v1/incidents", {"limit": str(top + 1)})).status == 400

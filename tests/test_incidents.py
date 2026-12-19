import json

from conftest import run_for

from regionpulse.transport import Request

BASE = {"incident_id": "INC-2026-001", "actor": "operator-1", "approval_ref": "APR-1"}


def pub(lab, region, **kw):
    return lab.publish_incident(region, **{**BASE, **kw})


def test_t11a_chain_and_idempotent_replay(lab):
    assert pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")[0] == 201
    lab.clock.advance(1)
    assert pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")[0] == 200
    assert pub(lab, "region-a", event_id="evt-0002", kind="update", previous_event_id="evt-0001",
               message="Mitigated")[0] == 201
    lab.clock.advance(1)
    assert pub(lab, "region-a", event_id="evt-0003", kind="resolved", previous_event_id="evt-0002",
               message="Resolved")[0] == 201
    feed = lab.apps["region-a"].handle(Request("GET", "/v1/incidents")).json()
    inc = feed["incidents"][0]
    assert inc["state"] == "RESOLVED" and inc["complete"]
    assert [u["event_id"] for u in inc["updates"]] == ["evt-0001", "evt-0002", "evt-0003"]
    # after resolution, corrections need a new incident
    assert pub(lab, "region-a", event_id="evt-0004", kind="update", previous_event_id="evt-0003",
               message="late")[0] == 409


def test_collision_wrong_region_and_unauthorized(lab):
    pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")
    assert pub(lab, "region-a", event_id="evt-0001", kind="open", message="Different text")[0] == 409
    req = Request("POST", "/operator/v1/incidents", headers={"x-regionpulse-operator": lab.operator_token},
                  body=json.dumps({**BASE, "owner_region": "region-a", "event_id": "evt-0009", "kind": "open",
                                   "message": "x"}).encode())
    assert lab.operators["region-b"].handle(req).status == 403  # region-b cannot publish region-a's incidents
    req.headers = {}
    assert lab.operators["region-a"].handle(req).status == 403


def test_other_region_cannot_edit_a_replicated_incident(lab):
    pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")
    run_for(lab, 5)
    status, body = pub(lab, "region-b", event_id="evt-0002", kind="update", previous_event_id="evt-0001",
                       message="taking over")
    assert status == 409 and body["type"].endswith("owned-elsewhere")


def test_t11c_two_updates_on_same_previous_only_one_wins(lab):
    pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")
    a = pub(lab, "region-a", event_id="evt-0002", kind="update", previous_event_id="evt-0001", message="one")
    b = pub(lab, "region-a", event_id="evt-0003", kind="update", previous_event_id="evt-0001", message="two")
    assert sorted([a[0], b[0]]) == [201, 409]


def test_partial_chain_on_replica_is_incomplete(lab):
    pub(lab, "region-a", event_id="evt-0001", kind="open", message="Investigating")
    run_for(lab, 5)
    lab.links["region-a"].manual_pause = True
    pub(lab, "region-a", event_id="evt-0002", kind="update", previous_event_id="evt-0001", message="Mitigated")
    # deliver only the update by hand, simulating a lost/out-of-order open on a fresh replica
    from regionpulse.store import RegionStore

    fresh = RegionStore(":memory:", "region-b", lab.clock)
    update_row = [r for r in lab.stores["region-a"].rows_after(0) if r.kind == "inc" and r.body["kind"] == "update"][0]
    fresh.apply_replicated(update_row)
    from regionpulse.api import RegionApp

    feed = RegionApp("region-b", lab.manifest, fresh, lab.clock).handle(Request("GET", "/v1/incidents")).json()
    assert feed["incidents"][0]["complete"] is False and feed["incidents"][0]["state"] == "OPEN"


def test_validation_rejects_bad_events(lab):
    bad = [
        dict(event_id="evt-0001", kind="open", message=""),
        dict(event_id="evt-0001", kind="open", message="x" * 501),
        dict(event_id="evt-0001", kind="open", message="bell\x07"),
        dict(event_id="EVT", kind="open", message="ok"),
        dict(event_id="evt-0001", kind="update", message="no previous"),
        dict(event_id="evt-0001", kind="open", message="ok", extra="field"),
    ]
    for b in bad:
        assert pub(lab, "region-a", **b)[0] == 400, b

from conftest import T0, run_for

from regionpulse.clock import SimClock
from regionpulse.probe import SyntheticRouter, SyntheticService, run_probe
from regionpulse.projection import project_store
from regionpulse.transport import InProcessEndpoint


def endpoint(mode="ok"):
    svc = SyntheticService("checkout-api")
    svc.set_mode(mode)
    return InProcessEndpoint("synthetic", SyntheticRouter({"checkout-api": svc}).handle)


def probe(ep, clock=None):
    return run_probe(ep, "/svc/checkout-api/health", "checkout-api", 3, clock or SimClock())


def test_t02a_good_probe():
    r = probe(endpoint())
    assert r["result"] == "ok" and r["duration_ms"] >= 0


def test_t02b_bad_answers_are_failures():
    assert probe(endpoint("timeout"))["result"] == "timeout"
    assert probe(endpoint("error"))["diagnostic"] == "http_503"
    assert probe(endpoint("redirect"))["diagnostic"] == "redirect_refused"
    assert probe(endpoint("malformed"))["result"] == "bad_body"
    assert probe(endpoint("wrong_service"))["diagnostic"] == "service_identity_mismatch"
    down = endpoint()
    down.down = True
    assert probe(down)["diagnostic"] == "connection_failed"


def test_t02c_wall_clock_step_does_not_break_duration():
    clock = SimClock(T0)

    class Stepping:
        def request(self, req, timeout):
            clock.skew_wall(-3600)  # wall clock jumps back mid-request
            clock.advance(4)  # and the probe takes longer than its deadline
            return endpoint().request(req, timeout)

    r = run_probe(Stepping(), "/svc/checkout-api/health", "checkout-api", 3, clock)
    assert r["duration_ms"] == 4000 and r["result"] == "timeout" and r["diagnostic"] == "late_response"


def test_duplicate_scheduler_delivery_replays_instead_of_reprobing(lab):
    w = lab.writers["region-a"]
    first = w.run_slot()
    lab.synthetic["region-a"]["checkout-api"].set_mode("error")
    second = w.run_slot()  # same slot, delivered twice
    assert {a["status"] for a in second} == {"replay"}
    assert [a.get("result") for a in second][:1] == ["ok"] == [a.get("result") for a in first][:1]


def test_t05a_delayed_replication_turns_remote_streams_unknown(lab, manifest):
    link = lab.links["region-a"]
    link.delay_s = 4 * manifest.probe_period_s
    run_for(lab, 6 * 60)
    proj = project_store(manifest, lab.stores["region-b"], lab.clock.now())
    a_streams = [s for svc in proj["services"] for s in svc["streams"] if s["producer_region"] == "region-a"]
    assert proj["aggregate"] == "UNKNOWN"
    assert all(s["state"] == "STALE" and s["effective"] == "UNKNOWN" for s in a_streams)
    # region-a itself still sees fresh data for its own streams
    own = project_store(manifest, lab.stores["region-a"], lab.clock.now())
    assert [s["state"] for svc in own["services"] for s in svc["streams"] if s["producer_region"] == "region-a"] == ["FRESH"] * 2


def test_t05b_out_of_order_delivery_never_regresses_status(manifest, clock, tmp_path):
    from regionpulse.lab import Lab
    from regionpulse.replicator import ReplicationLink

    lab = Lab(manifest, tmp_path / "l", clock)
    lab.links["region-a"] = ReplicationLink(lab.stores["region-a"], lab.stores["region-b"], clock, 0, shuffle_seed=1)
    lab.links["region-a"].manual_pause = True
    run_for(lab, 5 * 60)
    lab.links["region-a"].manual_pause = False
    lab.links["region-a"].poll()  # whole backlog in shuffled order
    proj = project_store(manifest, lab.stores["region-b"], clock.now())
    assert proj["aggregate"] == "OPERATIONAL"
    newest = [s["slot"] for svc in proj["services"] for s in svc["streams"] if s["producer_region"] == "region-a"]
    assert newest == ["2026-12-17T10:04:00Z"] * 2
    lab.close()


def test_replication_pause_flag_expires_by_itself(lab):
    from regionpulse.replicator import PAUSE_KEY

    lab.stores["region-a"].control_put_if_absent(PAUSE_KEY, {"expires_at": lab.clock.now() + 30})
    assert lab.links["region-a"].paused()
    lab.clock.advance(30)
    assert not lab.links["region-a"].paused()


def test_t05c_missing_heartbeat_is_visible_without_claiming_loss(lab, manifest):
    run_for(lab, 120)
    lab.stores["region-a"].unavailable = False
    acks_before = len(lab.acks["region-a"])
    lab.writers["region-a"].halted = True  # writer stops: no new heartbeats or observations
    run_for(lab, 300)
    assert len(lab.acks["region-a"]) == acks_before
    check = lab.check_markers("after halt", "region-a")
    assert len(check["present"]) == acks_before  # nothing acknowledged is missing
    proj = project_store(manifest, lab.stores["region-b"], lab.clock.now())
    assert proj["aggregate"] == "UNKNOWN"  # stale evidence, not "down"

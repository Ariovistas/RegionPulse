import itertools
import random

from regionpulse.projection import DEGRADED, OPERATIONAL, UNAVAILABLE, UNKNOWN, aggregate, project

T = 1_797_465_600 + 10 * 3600


def o(svc, region, slot, result="ok"):
    return {"service": svc, "producer_region": region, "slot_epoch": slot, "result": result,
            "payload_hash": f"{svc}{region}{slot}{result}"}


def proj(obs, now, services=("s",), regions=("a", "b")):
    return project(services, regions, 180, 5, now, obs)


def test_plan_example_stale_plus_fresh_success_is_unknown_then_degraded():
    t = T + 4 * 60 + 1  # 10:04:01
    obs = [o("s", "a", T), o("s", "b", T + 240)]
    assert proj(obs, t)["aggregate"] == UNKNOWN
    obs.append(o("s", "b", T + 300, "timeout"))
    assert proj(obs, T + 300)["aggregate"] == DEGRADED
    # A late-delivered old A event cannot replace a newer A slot.
    newer = [o("s", "a", T + 300), o("s", "b", T + 300)]
    assert proj(newer + [o("s", "a", T, "error")], T + 300)["aggregate"] == OPERATIONAL


def test_t06a_truth_table():
    now = T + 1000
    fresh_ok, fresh_fail, stale = o("s", "a", now - 10), o("s", "a", now - 10, "error"), o("s", "a", now - 500)
    future = o("s", "a", now + 60)
    assert proj([fresh_ok, o("s", "b", now)], now)["aggregate"] == OPERATIONAL
    assert proj([fresh_fail, o("s", "b", now, "timeout")], now)["aggregate"] == UNAVAILABLE
    assert proj([fresh_fail, o("s", "b", now)], now)["aggregate"] == DEGRADED
    assert proj([stale, o("s", "b", now)], now)["aggregate"] == UNKNOWN
    assert proj([o("s", "b", now)], now)["aggregate"] == UNKNOWN  # missing
    p = proj([future, o("s", "b", now)], now)
    assert p["aggregate"] == UNKNOWN and p["services"][0]["streams"][0]["state"] == "INVALID"
    # within the 5 s skew allowance the slot is accepted
    assert proj([o("s", "a", now + 4), o("s", "b", now)], now)["aggregate"] == OPERATIONAL


def test_conflicting_payloads_for_one_slot_fail_closed():
    now = T + 100
    p = proj([o("s", "a", now - 10), o("s", "a", now - 10, "error"), o("s", "b", now)], now)
    assert p["services"][0]["streams"][0]["state"] == "INVALID" and p["aggregate"] == UNKNOWN


def test_t06b_order_and_duplicates_do_not_matter():
    rng = random.Random(3)
    now = T + 3600
    obs = [o(s, r, now - k * 60, rng.choice(["ok", "ok", "error", "timeout"]))
           for s in ("x", "y") for r in ("a", "b") for k in range(10)]
    expected = project(("x", "y"), ("a", "b"), 180, 5, now, obs)
    for _ in range(25):
        shuffled = obs + rng.sample(obs, 10)
        rng.shuffle(shuffled)
        assert project(("x", "y"), ("a", "b"), 180, 5, now, shuffled) == expected


def oracle(states):
    """Independent restatement of the aggregate rule for E02."""
    fails = [s for s in states if s == "fail"]
    if fails and len(fails) == len(states):
        return UNAVAILABLE
    if fails:
        return DEGRADED
    if any(s in ("stale", "missing") for s in states):
        return UNKNOWN
    return OPERATIONAL


def test_e02_exhaustive_four_states_per_producer():
    now = T + 7200
    make = {"ok": lambda r: [o("s", r, now - 30)], "fail": lambda r: [o("s", r, now - 30, "error")],
            "stale": lambda r: [o("s", r, now - 400)], "missing": lambda r: []}
    regions = ("a", "b", "c")
    for combo in itertools.product(make, repeat=3):
        obs = [x for st, r in zip(combo, regions) for x in make[st](r)]
        assert project(("s",), regions, 180, 5, now, obs)["aggregate"] == oracle(combo), combo
        # no stale success is ever reported as current
        for st, stream in zip(combo, project(("s",), regions, 180, 5, now, obs)["services"][0]["streams"]):
            if st == "stale":
                assert stream["effective"] == UNKNOWN


def test_aggregate_empty_is_unknown():
    assert aggregate([]) == UNKNOWN

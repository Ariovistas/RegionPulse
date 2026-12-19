from regionpulse.metrics import availability, marker_gaps, recovery_interval


def series(outcomes, start=0, step=1):
    return [(start + i * step, o) for i, o in enumerate(outcomes)]


def test_t14a_golden_recovery_interval():
    # fault activated between a0=10 and a1=12; failures 12..20; successes from 25 with 3 in a row
    samples = [(5, "success"), (10, "success"), (12, "failure"), (15, "failure"), (20, "failure"),
               (25, "success"), (30, "success"), (35, "success")]
    r = recovery_interval(samples, 10, 12)
    assert r["outcome"] == "recovered"
    assert (r["lower_s"], r["upper_s"]) == (8, 15)
    assert r["detection_s"] == 2


def test_t14b_flapping_needs_sustained_successes():
    samples = series(["failure", "success", "failure", "success", "success", "failure", "success", "success",
                      "success"], start=10)
    r = recovery_interval(samples, 10, 10)
    assert r["outcome"] == "recovered" and r["first_sustained_success_t"] == 16 and r["last_failure_t"] == 15


def test_t14c_absence_is_not_zero():
    assert recovery_interval(series(["success"] * 5), 0, 0)["outcome"] == "no_observed_outage"
    censored = recovery_interval(series(["failure", "failure", "success", "success"]), 0, 0)
    assert censored["outcome"] == "censored" and censored["lower_s"] is None
    assert recovery_interval(series(["failure"]), None, None)["outcome"] == "inconclusive"
    assert recovery_interval([], 0, 0)["outcome"] == "inconclusive"


def test_availability_counts_unknown_separately():
    a = availability(["success"] * 8 + ["failure", "unknown"])
    assert (a["N"], a["S"], a["F"], a["U"]) == (10, 8, 1, 1)
    assert a["observed"] == 8 / 9 and a["lower_bound"] == 0.8
    assert availability([])["observed"] is None


def test_marker_gaps():
    acks = [{"marker_id": f"m{i}", "acked_at": i * 60.0, "status": "created"} for i in range(5)]
    acks.append({"marker_id": "m-x", "acked_at": 400.0, "status": "error"})
    r = marker_gaps(acks, {"m0", "m1", "m3"}, 500)
    assert r["acknowledged"] == 5 and r["missing"] == ["m2", "m4"] and r["uncertain"] == ["m-x"]
    assert r["contiguous_prefix_last"] == "m1" and r["observed_lag_s"] == 180
    assert marker_gaps(acks[:5], {f"m{i}" for i in range(5)}, 500)["missing"] == []

"""RP-C014: availability, recovery interval and marker-gap (RPO evidence) calculations.

Pure functions. Every result carries its formula version and denominators, and absence of
evidence is reported as such (no observed outage, right-censored, inconclusive), never as zero.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

FORMULA_VERSION = "rp-metrics/1"


def availability(outcomes: Iterable[str]) -> dict[str, Any]:
    """outcomes: 'success' | 'failure' | 'unknown' per scheduled sample slot."""
    s = f = u = 0
    for o in outcomes:
        if o == "success":
            s += 1
        elif o == "failure":
            f += 1
        else:
            u += 1
    n = s + f + u
    return {
        "formula": FORMULA_VERSION,
        "N": n, "S": s, "F": f, "U": u,
        "observed": (s / (s + f)) if (s + f) else None,
        "lower_bound": (s / n) if n else None,
    }


def recovery_interval(samples: list[tuple[float, str]], a0: float | None, a1: float | None,
                      sustain: int = 3) -> dict[str, Any]:
    """Recovery interval per plan S04 / Measurement.

    samples: (time, outcome) sorted by time. a0/a1: fault activation bracket.
    Interval = (max(0, f - a1), max(0, s - a0)] where s starts the first run of ``sustain``
    consecutive successes after a failure, and f is the last failure before s.
    """
    base = {"formula": FORMULA_VERSION, "sustain": sustain, "lower_s": None, "upper_s": None,
            "first_failure_t": None, "last_failure_t": None, "first_sustained_success_t": None}
    if a0 is None or a1 is None or a1 < a0:
        return {**base, "outcome": "inconclusive", "reason": "no verified fault activation bracket"}
    window = [(t, o) for t, o in sorted(samples) if t >= a0]
    if not window:
        return {**base, "outcome": "inconclusive", "reason": "no samples after activation"}
    first_fail = next((t for t, o in window if o == "failure"), None)
    if first_fail is None:
        return {**base, "outcome": "no_observed_outage", "reason": "no failed sample after activation"}
    last_fail = None
    for i, (t, o) in enumerate(window):
        if o == "failure":
            last_fail = t
            continue
        if last_fail is None:
            continue
        run = window[i:i + sustain]
        if len(run) == sustain and all(x == "success" for _, x in run):
            return {**base, "outcome": "recovered", "first_failure_t": first_fail, "last_failure_t": last_fail,
                    "first_sustained_success_t": t,
                    "lower_s": max(0.0, last_fail - a1), "upper_s": max(0.0, t - a0),
                    "detection_s": max(0.0, first_fail - a0)}
    return {**base, "outcome": "censored", "first_failure_t": first_fail, "last_failure_t": last_fail,
            "reason": f"no run of {sustain} consecutive successes before the observation ended"}


def marker_gaps(acknowledged: list[dict], present_ids: set[str], checked_at: float) -> dict[str, Any]:
    """RPO evidence for one producer.

    acknowledged: markers the producer acknowledged, each {"marker_id", "acked_at", "status"}.
    Markers with an ambiguous acknowledgement (status not 'created'/'replay') are listed but kept
    out of the confirmed denominator.
    """
    confirmed = sorted((m for m in acknowledged if m.get("status") in ("created", "replay")),
                       key=lambda m: m["acked_at"])
    uncertain = [m["marker_id"] for m in acknowledged if m.get("status") not in ("created", "replay")]
    missing = [m["marker_id"] for m in confirmed if m["marker_id"] not in present_ids]
    prefix_last = None
    for m in confirmed:
        if m["marker_id"] in present_ids:
            prefix_last = m
        else:
            break
    last_acked = confirmed[-1] if confirmed else None
    lag = None
    if last_acked and missing:
        ref = prefix_last["acked_at"] if prefix_last else None
        lag = (last_acked["acked_at"] - ref) if ref is not None else None
    return {
        "formula": FORMULA_VERSION,
        "checked_at": checked_at,
        "acknowledged": len(confirmed),
        "missing": missing,
        "uncertain": uncertain,
        "contiguous_prefix_last": prefix_last["marker_id"] if prefix_last else None,
        "observed_lag_s": lag,
        "note": "a missing marker is an observed recovery-point lag at check time, not proof of permanent loss",
    }


def observer_phases(baseline: list[tuple[float, str]], interval: dict[str, Any], sustain: int = 3) -> dict[str, Any]:
    """Classify one experiment's observation into the plan's phases.

    BASELINE (successes before a0) -> IMPAIRMENT (first failure .. last failure) -> RECOVERY_WINDOW
    (until the sustained success run) -> FINALIZED. Without ``sustain`` baseline successes the
    result is INCONCLUSIVE: an outage that was already there cannot be attributed to the fault.
    """
    ok_before = sum(1 for _, o in baseline if o == "success")
    phases = {"baseline_samples": len(baseline), "baseline_successes": ok_before}
    if ok_before < min(sustain, max(1, len(baseline))) or not baseline:
        return {**phases, "verdict": "INCONCLUSIVE", "phase": "BASELINE",
                "reason": "not enough successful baseline samples before activation"}
    outcome = interval.get("outcome")
    if outcome == "recovered":
        return {**phases, "verdict": "FINALIZED", "phase": "FINALIZED",
                "impairment": [interval["first_failure_t"], interval["last_failure_t"]],
                "recovery_window": [interval["last_failure_t"], interval["first_sustained_success_t"]]}
    if outcome == "no_observed_outage":
        return {**phases, "verdict": "FINALIZED", "phase": "FINALIZED", "impairment": None}
    if outcome == "censored":
        return {**phases, "verdict": "OPEN", "phase": "RECOVERY_WINDOW",
                "impairment": [interval["first_failure_t"], interval["last_failure_t"]]}
    return {**phases, "verdict": "INCONCLUSIVE", "phase": "IMPAIRMENT", "reason": interval.get("reason")}

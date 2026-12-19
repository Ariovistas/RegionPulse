"""RP-C005/RP-C006: freshness and deterministic status projection.

Pure functions only: no I/O, no clock, no cloud code. Given the same manifest, evaluation time
and set of observations, the output is identical regardless of insertion order or duplicates.

Rules (plan S04 / Consistency):
- newest valid scheduled slot per configured producer; slots more than ``future_skew_s`` ahead
  of ``now`` are INVALID and ignored;
- age = max(0, now - slot); older than ``stale_after_s`` is STALE;
- missing / stale / invalid -> UNKNOWN; fresh failure -> UNAVAILABLE; fresh success -> OPERATIONAL;
- aggregate: any fresh failure -> DEGRADED (UNAVAILABLE if every stream is a fresh failure);
  otherwise any unknown -> UNKNOWN; only all-fresh-success -> OPERATIONAL.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .canonical import utc_iso

OPERATIONAL = "OPERATIONAL"
DEGRADED = "DEGRADED"
UNAVAILABLE = "UNAVAILABLE"
UNKNOWN = "UNKNOWN"

SUCCESS_RESULTS = frozenset({"ok"})


def obs_pk(service: str, region: str) -> str:
    return f"OBS#{service}#{region}"


def hb_pk(region: str) -> str:
    return f"HB#{region}"


def aggregate(effectives: list[str]) -> str:
    if not effectives:
        return UNKNOWN
    if UNAVAILABLE in effectives:
        return UNAVAILABLE if all(e == UNAVAILABLE for e in effectives) else DEGRADED
    if UNKNOWN in effectives:
        return UNKNOWN
    return OPERATIONAL


def _stream(observations: list[dict], now: float, stale_after: int, skew: int) -> dict[str, Any]:
    valid: dict[int, set[str]] = {}
    by_slot: dict[int, dict] = {}
    invalid = 0
    for o in observations:
        slot = o.get("slot_epoch")
        if not isinstance(slot, int) or isinstance(slot, bool) or slot > now + skew:
            invalid += 1
            continue
        valid.setdefault(slot, set()).add(o.get("payload_hash") or repr(sorted(o.items())))
        by_slot[slot] = o
    if not valid:
        return {"state": "INVALID" if invalid else "MISSING", "effective": UNKNOWN, "raw_result": None,
                "slot": None, "age_s": None, "invalid_ignored": invalid}
    slot = max(valid)
    if len(valid[slot]) > 1:
        # Two different payloads for one slot: fail closed rather than pick one.
        return {"state": "INVALID", "effective": UNKNOWN, "raw_result": None, "slot": utc_iso(slot),
                "age_s": None, "invalid_ignored": invalid, "conflict": True}
    o = by_slot[slot]
    age = max(0, int(now - slot))
    raw = o.get("result")
    if age > stale_after:
        state, effective = "STALE", UNKNOWN
    elif raw in SUCCESS_RESULTS:
        state, effective = "FRESH", OPERATIONAL
    else:
        state, effective = "FRESH", UNAVAILABLE
    return {"state": state, "effective": effective, "raw_result": raw, "slot": utc_iso(slot), "age_s": age,
            "invalid_ignored": invalid}


def project(services: Iterable[str], regions: Iterable[str], stale_after_s: int, future_skew_s: int,
            now: float, observations: Iterable[dict]) -> dict[str, Any]:
    services = list(services)
    regions = list(regions)
    grouped: dict[tuple[str, str], list[dict]] = {}
    for o in observations:
        key = (o.get("service"), o.get("producer_region"))
        grouped.setdefault(key, []).append(o)

    out_services = []
    all_effectives: list[str] = []
    for svc in services:
        streams = []
        for region in regions:
            s = _stream(grouped.get((svc, region), []), now, stale_after_s, future_skew_s)
            streams.append({"producer_region": region, **s})
        effs = [s["effective"] for s in streams]
        all_effectives.extend(effs)
        out_services.append({"service": svc, "status": aggregate(effs), "streams": streams})
    return {"aggregate": aggregate(all_effectives), "services": out_services}


def project_store(manifest, store, now: float, history: int = 3) -> dict[str, Any]:
    """Read the latest few slots of every configured stream from one regional replica, then project."""
    observations = []
    for svc in manifest.services:
        for region in manifest.regions:
            for row in store.query_stream(obs_pk(svc, region), limit=history):
                observations.append(row.body)
    return project(manifest.services, manifest.regions, manifest.stale_after_s, manifest.future_skew_s, now, observations)


# -- incidents ------------------------------------------------------------------------
def incident_chains(events: Iterable[dict]) -> list[dict[str, Any]]:
    """Group append-only incident events into owner-region chains.

    A chain whose links are missing on this replica is reported as incomplete; resolution is
    never inferred from absence.
    """
    by_incident: dict[tuple[str, str], list[dict]] = {}
    for e in events:
        by_incident.setdefault((e["incident_id"], e["owner_region"]), []).append(e)
    chains = []
    for (incident_id, owner), evs in sorted(by_incident.items()):
        evs = sorted(evs, key=lambda e: (e["published_at"], e["event_id"]))
        ids = {e["event_id"] for e in evs}
        incomplete = any(e.get("previous_event_id") and e["previous_event_id"] not in ids for e in evs)
        has_open = any(e["kind"] == "open" for e in evs)
        last = evs[-1]
        state = "RESOLVED" if last["kind"] == "resolved" else "OPEN"
        chains.append({
            "incident_id": incident_id,
            "owner_region": owner,
            "state": state,
            "complete": has_open and not incomplete,
            "events": evs,
        })
    return chains

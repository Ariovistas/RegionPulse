"""Seeded synthetic history (no real data): used by ``seed-history`` and ``bench``.

Rows look exactly like what the regional writers produce, so the projection, the history API and
the status page read them the normal way. The RNG is seeded, so the same arguments give the same rows.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Any

from .canonical import slot_for, utc_iso
from .projection import hb_pk, obs_pk


def history_rows(manifest, end_t: float, days: float, seed: int = 7, store_region: str | None = None,
                 failure_rate: float = 0.004, incident_windows: int = 3) -> Iterator[tuple[str, str, str, str, dict, str]]:
    """Yield (kind, pk, sk, owner, body, origin) rows for every slot in [end_t - days, end_t).

    A few seeded multi-slot outage windows are added per service so uptime bars have something to show.
    """
    rng = random.Random(seed)
    period = manifest.probe_period_s
    last = slot_for(end_t, period)
    n_slots = int(days * 86400 // period)
    first = last - n_slots * period
    outages: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for svc in manifest.services:
        for region in manifest.regions:
            wins = []
            for _ in range(incident_windows):
                start = first + rng.randrange(n_slots) * period
                wins.append((start, start + rng.randint(3, 25) * period))
            outages[(svc, region)] = wins
    for i in range(n_slots):
        slot = first + i * period
        sk = utc_iso(slot)
        for region in manifest.regions:
            # As seen by ``store_region``: its own rows are local, the other region's arrived by replication.
            origin = "local" if region == (store_region or manifest.regions[0]) else "replicated"
            for svc in manifest.services:
                down = any(a <= slot < b for a, b in outages[(svc, region)])
                # Same vocabulary as the live writer (probe.py): "ok", or a failure class.
                result = "timeout" if down else ("error" if rng.random() < failure_rate else "ok")
                body: dict[str, Any] = {
                    "schema_version": 1, "kind": "observation", "service": svc, "producer_region": region,
                    "producer": f"writer-{region}", "slot_epoch": slot, "scheduled_slot": sk,
                    "observed_at": utc_iso(slot + rng.uniform(0.05, 0.8), millis=True), "result": result,
                    "duration_ms": rng.randint(8, 120) if result == "ok" else 2000,
                    "diagnostic": None if result == "ok" else ("deadline_exceeded" if down else "http_503"),
                    "seeded": True, "config_digest": manifest.digest,
                }
                yield "obs", obs_pk(svc, region), sk, region, body, origin
            hb = {"schema_version": 1, "kind": "heartbeat", "producer_region": region,
                  "marker_id": f"{region}:{sk}", "slot_epoch": slot, "scheduled_slot": sk,
                  "config_digest": manifest.digest}
            yield "hb", hb_pk(region), sk, region, hb, origin


def expected_row_count(manifest, days: float) -> int:
    slots = int(days * 86400 // manifest.probe_period_s)
    return slots * len(manifest.regions) * (len(manifest.services) + 1)

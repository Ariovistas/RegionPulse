"""RP-C015: bounded experiment orchestration.

Only three scenarios exist, both limited to the synthetic local lab:

- ``single-api``: the target region's API fails /ready and /v1/status (the plan's primary scenario);
- ``replication-pause``: rows written in the target region stop replicating to the other region;
- ``writer-halt``: the target region's scheduled writer stops (missing heartbeat, RP-C012 / T12B).

Each run is bound to an approval digest (scenario, target, duration, config digest, expiry).
The fault is a flag with an ``expires_at`` in the target region's private control table, checked
against the clock on every request, so it clears itself even if the controller dies. ``manual_stop``
deletes the flag directly and does not need the controller or the API.

States: DRAFT -> APPROVED -> RUNNING -> STOPPING -> RECOVERING -> COMPLETED, or ABORTED.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from .api import API_FAULT_KEY
from .canonical import digest, utc_iso
from .probe import WRITER_HALT_KEY
from .replicator import PAUSE_KEY
from .store import RegionStore

SCENARIOS = {"single-api": API_FAULT_KEY, "replication-pause": PAUSE_KEY, "writer-halt": WRITER_HALT_KEY}
SCENARIO_HELP = {
    "single-api": "the target region's public API fails /ready and /v1/status",
    "replication-pause": "rows written in the target region stop replicating to the other region",
    "writer-halt": "the target region's scheduler stops: no new observations or heartbeats",
}
APPROVAL_VALID_S = 600


class ExperimentRefused(Exception):
    pass


@dataclass
class Experiment:
    experiment_id: str
    scenario: str
    target_region: str
    duration_s: int
    config_digest: str
    state: str = "DRAFT"
    approval: dict | None = None
    activation: dict | None = None  # {"a0": t, "a1": t, "expires_at": t}
    transitions: list[dict] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id, "scenario": self.scenario, "target_region": self.target_region,
            "duration_s": self.duration_s, "config_digest": self.config_digest, "state": self.state,
            "approval_digest": self.approval["digest"] if self.approval else None,
            "activation": self.activation, "transitions": self.transitions,
        }


def manual_stop(store: RegionStore, scenario: str) -> bool:
    """Independent stop path: remove the fault flag directly from the target's control table."""
    return store.control_delete(SCENARIOS[scenario])


class ExperimentController:
    def __init__(self, manifest, stores: dict[str, RegionStore], clock) -> None:
        self.manifest = manifest
        self.stores = stores
        self.clock = clock
        self.runs: dict[str, Experiment] = {}
        self._ids = itertools.count(1)

    def _move(self, exp: Experiment, state: str, note: str = "") -> None:
        exp.state = state
        exp.transitions.append({"state": state, "t": self.clock.now(), "at": utc_iso(self.clock.now(), True), "note": note})

    def draft(self, scenario: str, target_region: str, duration_s: int) -> Experiment:
        if scenario not in SCENARIOS:
            raise ExperimentRefused(f"unknown scenario {scenario!r}; allowed: {sorted(SCENARIOS)}")
        if target_region not in self.manifest.regions:
            raise ExperimentRefused(f"{target_region!r} is not a region in this manifest")
        if isinstance(duration_s, bool) or not isinstance(duration_s, int) or not 1 <= duration_s <= self.manifest.max_experiment_s:
            raise ExperimentRefused(f"duration must be 1..{self.manifest.max_experiment_s} seconds")
        exp = Experiment(f"EXP-{next(self._ids):03d}", scenario, target_region, duration_s, self.manifest.digest)
        self.runs[exp.experiment_id] = exp
        self._move(exp, "DRAFT")
        return exp

    def _scope(self, exp: Experiment) -> dict:
        return {"experiment_id": exp.experiment_id, "scenario": exp.scenario, "target_region": exp.target_region,
                "duration_s": exp.duration_s, "config_digest": exp.config_digest, "profile": self.manifest.profile}

    def approve(self, exp: Experiment, approver: str) -> dict:
        if exp.state != "DRAFT":
            raise ExperimentRefused(f"{exp.experiment_id} is {exp.state}, not DRAFT")
        expires = self.clock.now() + APPROVAL_VALID_S
        scope = self._scope(exp)
        exp.approval = {"approver": approver, "expires_at": expires, "digest": digest({**scope, "expires_at": expires})}
        self._move(exp, "APPROVED", f"approved by {approver}")
        return exp.approval

    def start(self, exp: Experiment, approval_digest: str) -> dict:
        now = self.clock.now()
        if exp.state != "APPROVED" or not exp.approval:
            raise ExperimentRefused(f"{exp.experiment_id} is not approved")
        expected = digest({**self._scope(exp), "expires_at": exp.approval["expires_at"]})
        if approval_digest != exp.approval["digest"] or approval_digest != expected:
            raise ExperimentRefused("approval digest does not match this experiment's scope")
        if now >= exp.approval["expires_at"]:
            self._move(exp, "ABORTED", "approval expired before start")
            raise ExperimentRefused("approval expired")
        if exp.config_digest != self.manifest.digest:
            raise ExperimentRefused("manifest changed since approval")
        for other in self.runs.values():
            if (other is not exp and other.state in ("RUNNING", "STOPPING")
                    and other.activation and now < other.activation["expires_at"]):
                    raise ExperimentRefused(f"{other.experiment_id} is still active; one experiment at a time")
        store = self.stores[exp.target_region]
        key = SCENARIOS[exp.scenario]
        existing = store.control_get(key)
        if existing and now < existing["expires_at"]:
            raise ExperimentRefused(f"a {exp.scenario} fault is already active on {exp.target_region}")
        if existing:
            store.control_delete(key)  # expired leftover
        a0 = self.clock.now()
        expires_at = a0 + exp.duration_s
        flag = {"experiment_id": exp.experiment_id, "approval_digest": approval_digest, "expires_at": expires_at}
        if not store.control_put_if_absent(key, flag):
            raise ExperimentRefused("another fault flag appeared concurrently")
        confirmed = store.control_get(key)
        a1 = self.clock.now()
        if not confirmed or confirmed.get("experiment_id") != exp.experiment_id:
            raise ExperimentRefused("fault flag could not be confirmed")
        exp.activation = {"a0": a0, "a1": a1, "expires_at": expires_at}
        self._move(exp, "RUNNING", f"{exp.scenario} on {exp.target_region} until {utc_iso(expires_at)}")
        return exp.activation

    def stop(self, exp: Experiment, reason: str = "operator stop") -> None:
        if exp.state != "RUNNING":
            raise ExperimentRefused(f"{exp.experiment_id} is {exp.state}")
        self._move(exp, "STOPPING", reason)
        manual_stop(self.stores[exp.target_region], exp.scenario)
        exp.activation["stopped_at"] = self.clock.now()
        self._move(exp, "RECOVERING")

    def expire_if_due(self, exp: Experiment) -> bool:
        """Mark a run whose flag expired by itself. Clears the stale flag row."""
        if exp.state == "RUNNING" and self.clock.now() >= exp.activation["expires_at"]:
            self._move(exp, "STOPPING", "fault flag expired on its own")
            manual_stop(self.stores[exp.target_region], exp.scenario)
            exp.activation["stopped_at"] = exp.activation["expires_at"]
            self._move(exp, "RECOVERING")
            return True
        return False

    def complete(self, exp: Experiment, recovered: bool, note: str = "") -> None:
        if exp.state != "RECOVERING":
            raise ExperimentRefused(f"{exp.experiment_id} is {exp.state}")
        self._move(exp, "COMPLETED" if recovered else "ABORTED", note)

"""RP-C002/RP-C003: synthetic services, probes and the scheduled regional writer.

Probes only reach targets named in the manifest (no free-form URLs). A failed, late or
malformed probe is recorded as a failure, never as success. One canonical outcome per
(service, region, slot): a duplicate scheduler delivery returns the recorded payload instead
of probing again, so a retry can never manufacture a success for the same slot.
"""

from __future__ import annotations

import json
from typing import Any

from .canonical import slot_for, utc_iso
from .projection import hb_pk, obs_pk
from .store import ConflictError, RegionStore
from .transport import EndpointError, EndpointTimeout, Request, Response, json_response

WRITER_HALT_KEY = "fault:writer-halt"
PROBE_CONTRACT = 1
MAX_PROBE_BODY = 4096
SYNTHETIC_MODES = ("ok", "error", "timeout", "malformed", "redirect", "wrong_service")


class SyntheticService:
    """A tiny synthetic service. Its ``mode`` is the lab's knob for service-level faults."""

    def __init__(self, service_id: str) -> None:
        self.service_id = service_id
        self.mode = "ok"

    def set_mode(self, mode: str) -> None:
        if mode not in SYNTHETIC_MODES:
            raise ValueError(f"unknown synthetic mode {mode!r}")
        self.mode = mode

    def handle(self, req: Request) -> Response:
        if req.method != "GET" or req.path != "/health":
            return json_response(404, {"error": "not found"})
        if self.mode == "timeout":
            raise EndpointTimeout(f"{self.service_id} did not answer")
        if self.mode == "error":
            return json_response(503, {"service": self.service_id, "status": "error"})
        if self.mode == "malformed":
            return Response(200, {"content-type": "application/json"}, b"{not json")
        if self.mode == "redirect":
            return Response(302, {"location": "http://elsewhere.invalid/"}, b"")
        sid = "someone-else" if self.mode == "wrong_service" else self.service_id
        return json_response(200, {"service": sid, "status": "ok", "contract": PROBE_CONTRACT})


class SyntheticRouter:
    """Serves several synthetic services on one endpoint: /svc/<id>/health."""

    def __init__(self, services: dict[str, SyntheticService]) -> None:
        self.services = services

    def handle(self, req: Request) -> Response:
        parts = req.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "svc" and parts[1] in self.services:
            return self.services[parts[1]].handle(Request(req.method, "/" + parts[2], req.query, req.headers))
        return json_response(404, {"error": "not found"})


def run_probe(endpoint, path: str, service_id: str, timeout_s: float, clock) -> dict[str, Any]:
    """Probe one predefined target. Returns result + duration (monotonic) + bounded diagnostic."""
    start = clock.monotonic()
    result, diagnostic = "ok", "ok"
    try:
        resp = endpoint.request(Request("GET", path), timeout=timeout_s)
        if 300 <= resp.status < 400:
            result, diagnostic = "error", "redirect_refused"
        elif resp.status != 200:
            result, diagnostic = "error", f"http_{resp.status}"
        elif len(resp.body) > MAX_PROBE_BODY:
            result, diagnostic = "bad_body", "body_too_large"
        else:
            try:
                body = json.loads(resp.body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                body = None
            if not isinstance(body, dict) or body.get("contract") != PROBE_CONTRACT or body.get("status") != "ok":
                result, diagnostic = "bad_body", "contract_mismatch"
            elif body.get("service") != service_id:
                result, diagnostic = "bad_body", "service_identity_mismatch"
    except EndpointTimeout:
        result, diagnostic = "timeout", "deadline_exceeded"
    except EndpointError:
        result, diagnostic = "error", "connection_failed"
    duration = max(0.0, clock.monotonic() - start)
    if duration > timeout_s and result == "ok":
        result, diagnostic = "timeout", "late_response"
    return {"result": result, "duration_ms": int(round(duration * 1000)), "diagnostic": diagnostic}


class RegionalWriter:
    """The regional scheduled writer. On AWS: EventBridge Scheduler -> Lambda in each region."""

    def __init__(self, region: str, manifest, store: RegionStore, synthetic_endpoint, clock) -> None:
        if store.region != region:
            raise ValueError("a writer only writes to its own region's store")
        self.region = region
        self.manifest = manifest
        self.store = store
        self.endpoint = synthetic_endpoint
        self.clock = clock
        self.halted = False  # simulates a stopped scheduler
        self.metrics = None  # optional MetricRegistry (RP-C012)

    def scheduler_stopped(self) -> bool:
        """True when the scheduler is halted by hand or by a bounded ``writer-halt`` lab fault."""
        if self.halted:
            return True
        try:
            flag = self.store.control_get(WRITER_HALT_KEY)
        except Exception:
            return False  # an unreadable store fails the write below instead
        return bool(flag) and self.clock.now() < flag["expires_at"]

    def _count(self, outcome: str, service: str | None = None, result: str | None = None) -> None:
        if self.metrics is None:
            return
        if service is None:
            self.metrics.inc("regionpulse_writer_slots_total", region=self.region, outcome=outcome)
        else:
            self.metrics.inc("regionpulse_probe_results_total", region=self.region, service=service, outcome=result)

    def run_slot(self, scheduled_at: float | None = None) -> list[dict[str, Any]]:
        """One scheduler invocation. Returns acknowledgements (used as RPO markers by the lab)."""
        if self.scheduler_stopped():
            self._count("skipped")
            return []
        t = self.clock.now() if scheduled_at is None else scheduled_at
        if t > self.clock.now() + self.manifest.future_skew_s:
            raise ValueError("scheduled time is in the future beyond the allowed clock skew")
        slot = slot_for(t, self.manifest.probe_period_s)
        sk = utc_iso(slot)
        acks = []
        for svc in self.manifest.services:
            pk = obs_pk(svc, self.region)
            existing = self.store.get(pk, sk)
            if existing is not None:
                acks.append({"pk": pk, "sk": sk, "status": "replay", "result": existing.body["result"]})
                continue
            p = run_probe(self.endpoint, f"/svc/{svc}/health", svc, self.manifest.probe_timeout_s, self.clock)
            body = {
                "schema_version": 1,
                "kind": "observation",
                "service": svc,
                "producer_region": self.region,
                "producer": f"writer-{self.region}",
                "slot_epoch": slot,
                "scheduled_slot": sk,
                "observed_at": utc_iso(self.clock.now(), millis=True),
                "result": p["result"],
                "duration_ms": p["duration_ms"],
                "diagnostic": p["diagnostic"],  # private: never in the public DTO
                "config_digest": self.manifest.digest,
            }
            try:
                status = self.store.put_local("obs", pk, sk, self.region, body)
            except ConflictError:
                status = "conflict"
            self._count(status, svc, p["result"])
            acks.append({"pk": pk, "sk": sk, "status": status, "result": p["result"]})
        # Heartbeat / marker: independent evidence of writer progress.
        hb = {
            "schema_version": 1,
            "kind": "heartbeat",
            "producer_region": self.region,
            "marker_id": f"{self.region}:{sk}",
            "slot_epoch": slot,
            "scheduled_slot": sk,
            "config_digest": self.manifest.digest,
        }
        try:
            status = self.store.put_local("hb", hb_pk(self.region), sk, self.region, hb)
        except ConflictError:
            status = "conflict"
        acks.append({"pk": hb_pk(self.region), "sk": sk, "status": status, "marker_id": hb["marker_id"],
                     "acked_at": self.clock.now()})
        self._count(status)
        return acks

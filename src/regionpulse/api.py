"""RP-C007, RP-C009, RP-C011: regional API handlers.

``RegionApp`` is the public, read-only regional API (/live, /ready, /v1/status, /v1/incidents).
``OperatorApp`` is the private administrative API for one region. It is never mounted on the
public router. Locally it is protected by a random operator token on a separate loopback port;
on AWS it would be an IAM-signed (SigV4) route on a separate regional endpoint.

Handlers take a ``Request`` and return a ``Response``, so the same code runs behind the local
HTTP server, in-process in the simulated lab, or behind API Gateway via ``lambda_adapter``.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hmac
import json
import re
import threading
import uuid
from collections import deque
from importlib import resources
from typing import Any

from .canonical import slot_for, utc_iso
from .monitoring import route_label, status_class
from .projection import SUCCESS_RESULTS, incident_chains, obs_pk, project_store
from .store import ConflictError, RegionStore, StoreUnavailable
from .transport import Request, Response, json_response

API_FAULT_KEY = "fault:single-api"
MAX_PUBLIC_PAYLOAD = 256 * 1024
MAX_MESSAGE = 500
INCIDENT_ID_RE = re.compile(r"^INC-[A-Z0-9-]{1,24}$")
EVENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{3,39}$")
ACTOR_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
STATE_FILTERS = ("all", "open", "resolved")
SERVICE_HISTORY_RE = re.compile(r"^/v1/services/([a-z][a-z0-9-]{1,30})/history$")
HISTORY_DEFAULT, HISTORY_MAX = 30, 100


def problem(status: int, code: str, title: str, detail: str, correlation_id: str) -> Response:
    return json_response(
        status,
        {"type": f"urn:regionpulse:problem:{code}", "title": title, "status": status, "detail": detail,
         "correlation_id": correlation_id},
        headers={"x-correlation-id": correlation_id},
        content_type="application/problem+json",
    )


def fault_active(store: RegionStore, key: str, now: float) -> bool:
    flag = store.control_get(key)
    return bool(flag) and now < flag["expires_at"]


class RegionApp:
    def __init__(self, region: str, manifest, store: RegionStore, clock) -> None:
        self.region = region
        self.manifest = manifest
        self.store = store
        self.clock = clock
        self.metrics = None  # optional MetricRegistry (RP-C012)
        self.logger = None  # optional StructuredLogger
        self.recent: deque[tuple[float, int]] = deque(maxlen=2000)  # (t, status) for error-rate alerts

    # -- routing -----------------------------------------------------------------------
    def handle(self, req: Request) -> Response:
        cid = req.headers.get("x-correlation-id") or uuid.uuid4().hex[:16]
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", cid):
            cid = uuid.uuid4().hex[:16]
        resp = self._dispatch(req, cid)
        resp.headers.setdefault("x-correlation-id", cid)
        resp.headers.setdefault("x-content-type-options", "nosniff")
        now = self.clock.now()
        self.recent.append((now, resp.status))
        if self.metrics is not None:
            self.metrics.inc("regionpulse_api_requests_total", region=self.region, route=route_label(req.path),
                             code=status_class(resp.status))
        if self.logger is not None and resp.status >= 500:
            self.logger.log("api_error", level="warning", region=self.region, route=route_label(req.path),
                            status=resp.status, correlation_id=cid)
        return resp

    def error_ratio(self, window_s: float = 60.0) -> float | None:
        """Share of 5xx answers among public requests in the last ``window_s`` seconds."""
        now = self.clock.now()
        recent = [code for t, code in list(self.recent) if now - t <= window_s and t <= now]
        if not recent:
            return None
        return sum(1 for c in recent if c >= 500) / len(recent)

    def _dispatch(self, req: Request, cid: str) -> Response:
        if req.method not in ("GET", "HEAD"):
            return problem(405, "method-not-allowed", "Method not allowed", "The public API is read-only.", cid)
        routes = {"/live": self._live, "/ready": self._ready, "/v1/status": self._status,
                  "/v1/incidents": self._incidents, "/v1/openapi.json": self._openapi}
        fn = routes.get(req.path)
        if fn is None:
            m = SERVICE_HISTORY_RE.match(req.path)
            if m is None:
                return problem(404, "not-found", "Not found", "No such resource.", cid)
            if m.group(1) not in self.manifest.services:
                return problem(404, "unknown-service", "Unknown service", "That service is not configured.", cid)
            fn = functools.partial(self._history, service=m.group(1))
        try:
            resp = fn(req, cid)
        except StoreUnavailable:
            return problem(503, "store-unavailable", "Status unavailable",
                           "This region cannot read its local store right now.", cid)
        if len(resp.body) > MAX_PUBLIC_PAYLOAD:
            return problem(500, "payload-too-large", "Response too large", "Response exceeded the public cap.", cid)
        return resp

    def _impaired(self) -> bool:
        return fault_active(self.store, API_FAULT_KEY, self.clock.now())

    # -- endpoints ---------------------------------------------------------------------
    def _live(self, req: Request, cid: str) -> Response:
        return json_response(200, {"live": True})

    def _ready(self, req: Request, cid: str) -> Response:
        # Local checks only: config present, local sentinel readable, no active lab fault.
        # Remote-region visibility is deliberately NOT a readiness condition.
        if self._impaired():
            return json_response(503, {"ready": False})
        self.store.read_sentinel()
        return json_response(200, {"ready": True, "region": self.region})

    def _status(self, req: Request, cid: str) -> Response:
        if req.query:
            return problem(400, "bad-query", "Unexpected query parameters", "/v1/status takes no parameters.", cid)
        if self._impaired():
            return problem(503, "lab-fault", "Status unavailable", "This region is impaired by a lab experiment.", cid)
        now = self.clock.now()
        proj = project_store(self.manifest, self.store, now)
        body = {
            "schema_version": 1,
            "served_region": self.region,
            "generated_at": utc_iso(now),
            "config_digest": self.manifest.digest,
            "aggregate": proj["aggregate"],
            "stale_after_s": self.manifest.stale_after_s,
            "services": [
                {
                    "service": s["service"],
                    "status": s["status"],
                    # Public allowlist: no diagnostics, durations or private fields.
                    "observations": [
                        {"producer_region": st["producer_region"], "state": st["state"],
                         "effective": st["effective"], "result": st["raw_result"],
                         "slot": st["slot"], "age_s": st["age_s"]}
                        for st in s["streams"]
                    ],
                }
                for s in proj["services"]
            ],
        }
        return json_response(200, body)

    def _incidents(self, req: Request, cid: str) -> Response:
        unknown = set(req.query) - {"cursor", "limit", "state"}
        if unknown:
            return problem(400, "bad-query", "Unknown parameter", f"Unknown parameter: {sorted(unknown)[0]}", cid)
        state = req.query.get("state", "all")
        if state not in STATE_FILTERS:
            return problem(400, "bad-query", "Bad state filter", "state must be all, open or resolved.", cid)
        try:
            limit = int(req.query.get("limit", "20"))
        except ValueError:
            return problem(400, "bad-query", "Bad limit", "limit must be an integer.", cid)
        if not 1 <= limit <= 100:
            return problem(400, "bad-query", "Bad limit", "limit must be between 1 and 100.", cid)
        after = None
        if "cursor" in req.query:
            after = decode_cursor(req.query["cursor"], state)
            if after is None:
                return problem(400, "bad-cursor", "Bad cursor", "The cursor is malformed or for another filter.", cid)

        events = [row.body for row in self.store.query_prefix("inc", "INC#")]
        chains = incident_chains(events)
        if state != "all":
            chains = [c for c in chains if c["state"].lower() == state]
        keyed = sorted(((c["events"][-1]["published_at"], c["incident_id"], c["owner_region"]), c) for c in chains)
        keyed.reverse()
        if after is not None:
            keyed = [(k, c) for k, c in keyed if k < after]
        page = keyed[:limit]
        items = [
            {
                "incident_id": c["incident_id"],
                "owner_region": c["owner_region"],
                "state": c["state"],
                "complete": c["complete"],
                "updates": [
                    {"event_id": e["event_id"], "kind": e["kind"], "message": e["message"],
                     "published_at": e["published_at"], "previous_event_id": e.get("previous_event_id")}
                    for e in c["events"]
                ],
            }
            for _, c in page
        ]
        next_cursor = encode_cursor(page[-1][0], state) if len(keyed) > limit else None
        return json_response(200, {"schema_version": 1, "served_region": self.region, "incidents": items,
                                   "next_cursor": next_cursor})


    def _openapi(self, req: Request, cid: str) -> Response:
        data = resources.files("regionpulse").joinpath("openapi.json").read_bytes()
        return Response(200, {"content-type": "application/json", "cache-control": "no-cache"}, data)

    def _history(self, req: Request, cid: str, service: str) -> Response:
        """Service detail: recent slots per producer region, with gaps counted from the schedule."""
        unknown = set(req.query) - {"region", "limit", "cursor"}
        if unknown:
            return problem(400, "bad-query", "Unknown parameter", f"Unknown parameter: {sorted(unknown)[0]}", cid)
        region = req.query.get("region")
        if region is not None and region not in self.manifest.regions:
            return problem(400, "bad-query", "Unknown region", "region must be one of the configured regions.", cid)
        try:
            limit = int(req.query.get("limit", str(HISTORY_DEFAULT)))
        except ValueError:
            return problem(400, "bad-query", "Bad limit", "limit must be an integer.", cid)
        if not 1 <= limit <= HISTORY_MAX:
            return problem(400, "bad-query", "Bad limit", f"limit must be between 1 and {HISTORY_MAX}.", cid)
        before = None
        if "cursor" in req.query:
            if region is None:
                return problem(400, "bad-cursor", "Bad cursor", "A cursor needs the region it was issued for.", cid)
            dec = decode_cursor(req.query["cursor"], f"history:{service}:{region}")
            if dec is None:
                return problem(400, "bad-cursor", "Bad cursor", "The cursor is malformed or for another filter.", cid)
            before = dec[0]
        if self._impaired():
            return problem(503, "lab-fault", "Status unavailable", "This region is impaired by a lab experiment.", cid)
        now = self.clock.now()
        period = self.manifest.probe_period_s
        streams = []
        for producer in ([region] if region else list(self.manifest.regions)):
            rows = self.store.query_stream(obs_pk(service, producer), limit=limit, before_sk=before)
            slots = []
            for row in rows:
                b = row.body
                se = b.get("slot_epoch")
                if not isinstance(se, int) or se > now + self.manifest.future_skew_s:
                    continue
                slots.append({"slot": b["scheduled_slot"], "result": b["result"],
                              "ok": b["result"] in SUCCESS_RESULTS, "age_s": max(0, int(now - se))})
            streams.append({"producer_region": producer, "slots": slots,
                            "gaps": _gaps([r.body.get("slot_epoch") for r in rows], period,
                                          slot_for(now, period) - period if before is None else None),
                            "next_cursor": (encode_cursor((rows[-1].sk, "", ""), f"history:{service}:{producer}")
                                            if len(rows) == limit else None)})
        return json_response(200, {"schema_version": 1, "served_region": self.region, "service": service,
                                   "generated_at": utc_iso(now), "probe_period_s": period,
                                   "stale_after_s": self.manifest.stale_after_s, "streams": streams})


def _gaps(slot_epochs: list, period: int, last_complete: int | None) -> list[dict]:
    """Missing scheduled slots between the observed ones (newest first input), plus a trailing gap."""
    eps = sorted({e for e in slot_epochs if isinstance(e, int) and not isinstance(e, bool)}, reverse=True)
    gaps = []
    if eps and last_complete is not None and last_complete - eps[0] >= period:
        missing = (last_complete - eps[0]) // period
        gaps.append({"from": utc_iso(eps[0] + period), "to": utc_iso(last_complete), "missing_slots": missing})
    for newer, older in zip(eps, eps[1:]):
        if newer - older > period:
            gaps.append({"from": utc_iso(older + period), "to": utc_iso(newer - period),
                         "missing_slots": (newer - older) // period - 1})
    return gaps


def encode_cursor(key: tuple, state: str) -> str:
    raw = json.dumps({"v": 1, "f": state, "k": list(key)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(text: str, state: str) -> tuple | None:
    if not isinstance(text, str) or len(text) > 512:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        obj = json.loads(raw)
    except (binascii.Error, ValueError):
        return None
    if not isinstance(obj, dict) or obj.get("v") != 1 or obj.get("f") != state:
        return None
    k = obj.get("k")
    if not (isinstance(k, list) and len(k) == 3 and all(isinstance(x, str) and len(x) <= 64 for x in k)):
        return None
    if state.startswith("history:") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", k[0]):
        return None
    return tuple(k)


# -- RP-C011: operator incident publication --------------------------------------------
_INCIDENT_FIELDS = {"incident_id", "event_id", "kind", "message", "previous_event_id", "approval_ref", "actor",
                    "owner_region"}


def _validate_incident(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return ["body must be a JSON object"]
    errs = [f"unknown field: {k}" for k in sorted(set(payload) - _INCIDENT_FIELDS)]
    if not isinstance(payload.get("incident_id"), str) or not INCIDENT_ID_RE.match(payload["incident_id"]):
        errs.append("incident_id must look like INC-2026-001")
    if not isinstance(payload.get("event_id"), str) or not EVENT_ID_RE.match(payload["event_id"]):
        errs.append("event_id must be 4-40 lower-case letters, digits or dashes")
    if payload.get("kind") not in ("open", "update", "resolved"):
        errs.append("kind must be open, update or resolved")
    msg = payload.get("message")
    if not isinstance(msg, str) or not msg.strip() or len(msg) > MAX_MESSAGE:
        errs.append(f"message must be 1-{MAX_MESSAGE} characters of plain text")
    elif any(ord(ch) < 32 and ch not in "\n" for ch in msg):
        errs.append("message must not contain control characters")
    prev = payload.get("previous_event_id")
    if payload.get("kind") == "open" and prev is not None:
        errs.append("an open event has no previous_event_id")
    if payload.get("kind") in ("update", "resolved") and (not isinstance(prev, str) or not EVENT_ID_RE.match(prev)):
        errs.append("update and resolved events need previous_event_id")
    if not isinstance(payload.get("approval_ref"), str) or not 1 <= len(payload["approval_ref"]) <= 64:
        errs.append("approval_ref is required (who approved this public text)")
    if not isinstance(payload.get("actor"), str) or not ACTOR_RE.match(payload["actor"]):
        errs.append("actor must be a pseudonym like 'operator-1'")
    if not isinstance(payload.get("owner_region"), str):
        errs.append("owner_region is required")
    return errs


class OperatorApp:
    """Private per-region operator API. Token check stands in for IAM request signing."""

    def __init__(self, region: str, manifest, store: RegionStore, clock, token: str) -> None:
        if len(token) < 16:
            raise ValueError("operator token too short")
        self.region = region
        self.manifest = manifest
        self.store = store
        self.clock = clock
        self._token = token
        self._lock = threading.Lock()  # regional serialization of incident chains

    def authorized(self, req: Request) -> bool:
        return hmac.compare_digest(req.headers.get("x-regionpulse-operator", ""), self._token)

    def handle(self, req: Request) -> Response:
        cid = uuid.uuid4().hex[:16]
        if not self.authorized(req):
            return problem(403, "forbidden", "Forbidden", "Operator credentials missing or wrong.", cid)
        if req.method == "POST" and req.path == "/operator/v1/incidents":
            try:
                payload = json.loads(req.body.decode("utf-8") or "null")
            except (ValueError, UnicodeDecodeError):
                return problem(400, "bad-json", "Bad JSON", "Body is not valid JSON.", cid)
            status, body = self.publish(payload)
            if status >= 400:
                return problem(status, body["code"], body["title"], body["detail"], cid)
            return json_response(status, body)
        return problem(404, "not-found", "Not found", "No such operator route.", cid)

    def publish(self, payload: Any) -> tuple[int, dict]:
        errs = _validate_incident(payload)
        if errs:
            return 400, {"code": "invalid-incident", "title": "Invalid incident event", "detail": "; ".join(errs)}
        if payload["owner_region"] != self.region:
            return 403, {"code": "wrong-region", "title": "Wrong region",
                         "detail": f"This endpoint only publishes incidents owned by {self.region}."}
        iid = payload["incident_id"]
        other = self.manifest.other_region(self.region)
        pk = f"INC#{iid}#{self.region}"
        with self._lock:
            if self.store.query_stream(f"INC#{iid}#{other}", limit=1):
                return 409, {"code": "owned-elsewhere", "title": "Incident owned by another region",
                             "detail": f"{iid} is owned by {other}; start a new incident instead of editing it."}
            chain = list(reversed(self.store.query_stream(pk, limit=100)))  # oldest first
            for row in chain:
                if row.body["event_id"] == payload["event_id"]:
                    same = all(row.body.get(k) == payload.get(k)
                               for k in ("kind", "message", "previous_event_id", "incident_id"))
                    if same:
                        return 200, {"status": "replay", "event_id": payload["event_id"]}
                    return 409, {"code": "event-collision", "title": "Event id already used",
                                 "detail": "This event id exists with different content."}
            if payload["kind"] == "open":
                if chain:
                    return 409, {"code": "already-open", "title": "Incident exists",
                                 "detail": f"{iid} already has events."}
            else:
                if not chain:
                    return 409, {"code": "no-incident", "title": "No such incident", "detail": f"{iid} was never opened."}
                head = chain[-1].body
                if head["kind"] == "resolved":
                    return 409, {"code": "resolved", "title": "Incident resolved",
                                 "detail": "Corrections after resolution need a new incident."}
                if head["event_id"] != payload["previous_event_id"]:
                    return 409, {"code": "stale-previous", "title": "Not the latest event",
                                 "detail": f"previous_event_id must be {head['event_id']}."}
            now = self.clock.now()
            published = utc_iso(now, millis=True)
            body = {
                "schema_version": 1,
                "kind_of_record": "incident_event",
                "incident_id": iid,
                "event_id": payload["event_id"],
                "kind": payload["kind"],
                "message": payload["message"],
                "previous_event_id": payload.get("previous_event_id"),
                "owner_region": self.region,
                "actor": payload["actor"],
                "approval_ref": payload["approval_ref"],
                "published_at": published,
            }
            try:
                self.store.put_local("inc", pk, f"{published}#{payload['event_id']}", self.region, body)
            except ConflictError:
                return 409, {"code": "event-collision", "title": "Collision", "detail": "Key collision."}
        return 201, {"status": "created", "event_id": payload["event_id"], "published_at": published}

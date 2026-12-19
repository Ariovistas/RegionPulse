"""RP-C008 (local simulation): health-aware routing for the shared hostname.

This is a ROUTING SIMULATION, not DNS parity. It mimics the parts of Route 53 latency records
with health checks that matter for honest measurement:

- health checks hit each region's own /ready, never the shared name;
- a region is marked unhealthy after ``failure_threshold`` failed checks and healthy again after
  the same number of passing checks;
- the "DNS answer" is the most preferred healthy region; if every region is unhealthy the
  preferred region is still returned (the all-unhealthy fallback);
- clients keep using an answer for ``answer_ttl_s`` (resolver caching), so failover is not instant.

It also serves the static status shell, standing in for CloudFront + two S3 origins.
"""

from __future__ import annotations

import mimetypes
import uuid
from importlib import resources

from .api import problem
from .transport import EndpointError, EndpointTimeout, Request, Response

STATIC_FILES = {"/": "index.html", "/index.html": "index.html", "/static/app.js": "app.js",
                "/static/status-model.js": "status-model.js", "/static/app.css": "app.css",
                "/static/history-model.js": "history-model.js"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


class HealthRouter:
    def __init__(self, regions: list[tuple[str, object]], clock, check_period_s: int = 10,
                 failure_threshold: int = 2, answer_ttl_s: int = 30, timeout_s: float = 2.0) -> None:
        self.regions = regions  # in preference order (stands in for "lowest latency")
        self.clock = clock
        self.check_period_s = check_period_s
        self.failure_threshold = failure_threshold
        self.answer_ttl_s = answer_ttl_s
        self.timeout_s = timeout_s
        self.health = {name: {"healthy": True, "fails": 0, "passes": 0, "last_check": None} for name, _ in regions}
        self._endpoints = dict(regions)
        self._cached: tuple[str, float] | None = None  # (answer, expires_at)
        self.log: list[dict] = []

    # -- health checks -----------------------------------------------------------------
    def check_once(self) -> None:
        for name, ep in self.regions:
            ok = False
            try:
                ok = ep.request(Request("GET", "/ready"), timeout=self.timeout_s).status == 200
            except (EndpointTimeout, EndpointError):
                ok = False
            h = self.health[name]
            h["last_check"] = self.clock.now()
            if ok:
                h["passes"] += 1
                h["fails"] = 0
                if not h["healthy"] and h["passes"] >= self.failure_threshold:
                    h["healthy"] = True
                    self.log.append({"t": self.clock.now(), "region": name, "healthy": True})
            else:
                h["fails"] += 1
                h["passes"] = 0
                if h["healthy"] and h["fails"] >= self.failure_threshold:
                    h["healthy"] = False
                    self.log.append({"t": self.clock.now(), "region": name, "healthy": False})

    def authoritative_answer(self) -> str:
        for name, _ in self.regions:
            if self.health[name]["healthy"]:
                return name
        return self.regions[0][0]  # all unhealthy: an answer is still returned

    def resolve(self) -> str:
        now = self.clock.now()
        if self._cached and now < self._cached[1]:
            return self._cached[0]
        answer = self.authoritative_answer()
        self._cached = (answer, now + self.answer_ttl_s)
        return answer

    # -- request handling --------------------------------------------------------------
    def handle(self, req: Request) -> Response:
        if req.path in STATIC_FILES and req.method in ("GET", "HEAD"):
            return self._static(STATIC_FILES[req.path])
        cid = uuid.uuid4().hex[:16]
        if not (req.path.startswith("/v1/") and req.method in ("GET", "HEAD")):
            return problem(404, "not-found", "Not found", "The shared hostname serves the status page and /v1 only.", cid)
        region = self.resolve()
        fwd = Request(req.method, req.path, dict(req.query), {"x-correlation-id": cid})
        try:
            resp = self._endpoints[region].request(fwd, timeout=self.timeout_s)
        except EndpointTimeout:
            return problem(504, "upstream-timeout", "Region timed out", "The selected region did not answer in time.", cid)
        except EndpointError:
            return problem(502, "upstream-unreachable", "Region unreachable", "The selected region refused the connection.", cid)
        resp.headers["x-regionpulse-route"] = region
        return resp

    def _static(self, name: str) -> Response:
        data = resources.files("regionpulse.web").joinpath(name).read_bytes()
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".js"):
            ctype = "text/javascript"
        return Response(200, {"content-type": f"{ctype}; charset=utf-8", "cache-control": "no-cache",
                              "content-security-policy": CSP, "x-content-type-options": "nosniff",
                              "referrer-policy": "no-referrer"}, data)

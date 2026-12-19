"""``regionpulse local up``: the same lab on real loopback HTTP servers and the real clock.

Ports come from the manifest's ``local_ports`` and every server binds 127.0.0.1 only.
- router port: status page + shared /v1 API (the "shared hostname");
- one port per region: that region's own public API (the "region-specific endpoint");
- synthetic, synthetic+1: the synthetic services each region probes;
- admin port: private operator API (incidents, experiments, lab knobs), token-protected.

The operator token is written to ``<data-dir>/operator.token`` (mode 0600) and is what the CLI
sends. On AWS this would be SigV4-signed requests to a separate regional endpoint instead.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .api import problem
from .backup import rehearse
from .clock import SystemClock
from .experiment import SCENARIO_HELP, SCENARIOS, ExperimentRefused, manual_stop
from .fixtures import history_rows
from .lab import Lab
from .probe import SYNTHETIC_MODES
from .transport import HttpEndpoint, Request, Response, json_response

HOST = "127.0.0.1"
CONSOLE_FILES = {"/console": "console.html", "/console/": "console.html", "/static/console.js": "console.js",
                 "/static/console.css": "console.css"}
CONSOLE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
               "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


HOP_HEADERS = frozenset({"server", "date", "content-length", "connection", "transfer-encoding", "keep-alive"})

def console_static(name: str) -> Response:
    from importlib import resources

    data = resources.files("regionpulse.web").joinpath(name).read_bytes()
    ctype = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[name.rsplit(".", 1)[1]]
    return Response(200, {"content-type": f"{ctype}; charset=utf-8", "cache-control": "no-cache",
                          "content-security-policy": CONSOLE_CSP, "x-content-type-options": "nosniff",
                          "referrer-policy": "no-referrer", "x-frame-options": "DENY"}, data)
MAX_BODY = 16 * 1024


def serve(handler_fn, port: int, bind: str = HOST) -> ThreadingHTTPServer:
    """Serve on ``bind`` (loopback by default). A container passes 0.0.0.0 with ``--bind`` and
    publishes the ports on 127.0.0.1 only; see compose.yaml."""
    class H(BaseHTTPRequestHandler):
        server_version = "RegionPulse"
        sys_version = ""

        def _go(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            if length > MAX_BODY:
                self.send_error(413)
                return
            body = self.rfile.read(length) if length else b""
            req = Request.from_target(self.command, self.path, dict(self.headers.items()), body)
            try:
                resp = handler_fn(req)
            except Exception:  # never leak a stack trace to a client
                resp = problem(500, "internal", "Internal error", "Unexpected error.", "-")
            self.send_response(resp.status)
            for k, v in resp.headers.items():
                # The router forwards an upstream response; its framing headers would be sent twice.
                if k.lower() not in HOP_HEADERS:
                    self.send_header(k, v)
            self.send_header("content-length", str(len(resp.body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(resp.body)

        do_GET = do_POST = do_HEAD = _go

        def log_message(self, fmt, *args):  # quiet by default
            pass

    httpd = ThreadingHTTPServer((bind, port), H)  # port 0 picks a free port
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return httpd


class LiveStack:
    def __init__(self, manifest, data_dir: str | Path, seed_days: float = 0, bind: str = HOST) -> None:
        if manifest.profile != "local" or not manifest.local_ports:
            raise ValueError("local up needs a local-profile manifest with local_ports")
        self.manifest = manifest
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.servers: list[ThreadingHTTPServer] = []
        ports = manifest.local_ports
        synth_ports = {r: ports["synthetic"] + i for i, r in enumerate(manifest.regions)}

        def factory(name: str, handler):
            kind, _, region = name.partition(":")
            if kind == "synthetic":
                port = synth_ports[region]
            elif kind == "direct":
                port = ports[region]
            else:
                port = ports["router"]
            self.servers.append(serve(handler, port, bind))
            return HttpEndpoint(name, HOST, port)

        self.lab = Lab(manifest, self.data_dir / "lab", SystemClock(), replication_delay_s=2.0, fsync=True,
                       endpoint_factory=factory)
        if seed_days:
            self.seeded = self.seed_history(seed_days)
        self.servers.append(serve(self.admin, ports["admin"], bind))
        token_path = self.data_dir / "operator.token"
        token_path.write_text(self.lab.operator_token, encoding="utf-8")
        os.chmod(token_path, 0o600)
        self._stop = threading.Event()

    def seed_history(self, days: float) -> dict[str, int]:
        """Pre-load seeded synthetic history (same rows in both stores, as if replicated) so the
        status page's uptime bars have something to show. Writers carry on from the next slot."""
        end = self.lab.clock.now() - self.manifest.probe_period_s
        loaded = {}
        for region, store in self.lab.stores.items():
            loaded[region] = store.bulk_load(history_rows(self.manifest, end, days, seed=11, store_region=region))
        for link in self.lab.links.values():
            link.skip_existing()
        return loaded

    # -- private admin API -------------------------------------------------------------
    def _origin_ok(self, req: Request) -> bool:
        """DNS-rebinding and cross-site guard: the admin API only answers its own loopback origin."""
        port = self.manifest.local_ports["admin"]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host = req.headers.get("host")
        if host is not None and host not in allowed:
            return False
        origin = req.headers.get("origin")
        return origin is None or origin in {f"http://{h}" for h in allowed}

    def admin(self, req: Request) -> Response:
        lab = self.lab
        path = urlsplit(req.path).path
        if not self._origin_ok(req):
            return problem(403, "bad-origin", "Forbidden", "The admin API only answers its own loopback origin.", "-")
        if req.method in ("GET", "HEAD") and path in CONSOLE_FILES:
            return console_static(CONSOLE_FILES[path])
        if not lab.operators[lab.manifest.regions[0]].authorized(req):
            return problem(403, "forbidden", "Forbidden", "Operator token missing or wrong.", "-")
        m = re.fullmatch(r"/regions/([a-z0-9-]+)/operator/v1/incidents", path)
        if m and req.method == "POST":
            region = m.group(1)
            if region not in lab.operators:
                return problem(404, "not-found", "No such region", region, "-")
            return lab.operators[region].handle(Request("POST", "/operator/v1/incidents", {}, req.headers, req.body))
        try:
            payload = json.loads(req.body or b"null") if req.method == "POST" else None
        except ValueError:
            return problem(400, "bad-json", "Bad JSON", "Body is not valid JSON.", "-")
        if path == "/operator/v1/experiments" and req.method == "GET":
            return json_response(200, [e.to_json() for e in lab.controller.runs.values()])
        if path == "/operator/v1/experiments" and req.method == "POST":
            if not isinstance(payload, dict):
                return problem(400, "bad-request", "Bad request", "JSON object expected.", "-")
            try:
                exp = lab.controller.draft(payload.get("scenario"), payload.get("target_region"), payload.get("duration_s"))
                approval = lab.controller.approve(exp, str(payload.get("approver", "operator"))[:40])
                lab.controller.start(exp, approval["digest"])
            except ExperimentRefused as exc:
                return problem(409, "refused", "Experiment refused", str(exc), "-")
            return json_response(201, exp.to_json())
        if path == "/operator/v1/experiments/draft" and req.method == "POST":
            if not isinstance(payload, dict):
                return problem(400, "bad-request", "Bad request", "JSON object expected.", "-")
            try:
                exp = lab.controller.draft(payload.get("scenario"), payload.get("target_region"), payload.get("duration_s"))
            except ExperimentRefused as exc:
                return problem(409, "refused", "Experiment refused", str(exc), "-")
            return json_response(201, exp.to_json())
        m = re.fullmatch(r"/operator/v1/experiments/(EXP-[0-9]{3})/(approve|start)", path)
        if m and req.method == "POST":
            exp = lab.controller.runs.get(m.group(1))
            if exp is None:
                return problem(404, "not-found", "No such experiment", m.group(1), "-")
            try:
                if m.group(2) == "approve":
                    approver = str((payload or {}).get("approver", "operator"))[:40] if isinstance(payload, dict) else "operator"
                    return json_response(200, {**exp.to_json(), "approval": lab.controller.approve(exp, approver)})
                digest_ = payload.get("approval_digest") if isinstance(payload, dict) else None
                lab.controller.start(exp, str(digest_))
            except ExperimentRefused as exc:
                return problem(409, "refused", "Experiment refused", str(exc), "-")
            return json_response(200, exp.to_json())
        if path == "/operator/v1/metrics" and req.method == "GET":
            lab.collect_metrics()
            return Response(200, {"content-type": "text/plain; version=0.0.4; charset=utf-8", "cache-control": "no-store"},
                            lab.metrics.to_prometheus().encode("utf-8"))
        if path == "/operator/v1/metrics.json" and req.method == "GET":
            lab.collect_metrics()
            return json_response(200, lab.metrics.to_json())
        if path == "/operator/v1/alerts" and req.method == "GET":
            return json_response(200, {"active": lab.alerts.active(), "all": lab.alerts.all(),
                                       "history": lab.alerts.history[-100:]})
        if path == "/operator/v1/overview" and req.method == "GET":
            return json_response(200, self.overview())
        if path == "/operator/v1/logs" and req.method == "GET":
            return json_response(200, {"records": lab.logger.records[-100:]})
        if path == "/operator/v1/restore/rehearse" and req.method == "POST":
            region = payload.get("region") if isinstance(payload, dict) else None
            if region not in lab.stores:
                return problem(400, "bad-request", "Unknown region", "region must be a configured region.", "-")
            report = rehearse(lab.stores[region], self.data_dir / "restore-rehearsals", lab.clock)
            lab.logger.log("restore_rehearsal", region=region, passed=report["passed"])
            return json_response(200, report)
        m = re.fullmatch(r"/operator/v1/experiments/(EXP-[0-9]{3})/stop", path)
        if m and req.method == "POST":
            exp = lab.controller.runs.get(m.group(1))
            if exp is None:
                return problem(404, "not-found", "No such experiment", m.group(1), "-")
            try:
                lab.controller.stop(exp)
            except ExperimentRefused as exc:
                return problem(409, "refused", "Not running", str(exc), "-")
            return json_response(200, exp.to_json())
        if path == "/operator/v1/faults/clear" and req.method == "POST":
            cleared = [f"{r}:{s}" for r in lab.stores for s in SCENARIOS
                       if manual_stop(lab.stores[r], s)]
            return json_response(200, {"cleared": cleared})
        if path == "/operator/v1/synthetic" and req.method == "POST":
            if not isinstance(payload, dict):
                return problem(400, "bad-request", "Bad request", "JSON object expected.", "-")
            region, svc, mode = payload.get("region"), payload.get("service"), payload.get("mode")
            if region not in lab.synthetic or svc not in lab.synthetic[region] or mode not in SYNTHETIC_MODES:
                return problem(400, "bad-request", "Bad synthetic setting", "Unknown region, service or mode.", "-")
            lab.synthetic[region][svc].set_mode(mode)
            return json_response(200, {"region": region, "service": svc, "mode": mode})
        if path == "/operator/v1/markers" and req.method == "GET":
            checks = [lab.check_markers("observer request", r) for r in lab.manifest.regions]
            return json_response(200, {"acks": lab.acks, "checks": checks})
        if path == "/operator/v1/routing" and req.method == "GET":
            return json_response(200, {"health": lab.router.health, "answer": lab.router.authoritative_answer(),
                                       "log": lab.router.log})
        return problem(404, "not-found", "Not found", "No such admin route.", "-")

    def overview(self) -> dict:
        lab = self.lab
        snap = lab.collect_metrics()
        regions = []
        for r in lab.manifest.regions:
            h = lab.router.health[r]
            regions.append({"region": r, "healthy": h["healthy"], "last_check": h["last_check"],
                            "store_readable": snap.store_readable.get(r), "rows": lab.stores[r].count(),
                            "conflicts": snap.conflicts.get(r, 0),
                            "heartbeat_age_s": {p: snap.heartbeat_age.get((r, p)) for p in lab.manifest.regions},
                            "api_5xx_ratio_60s": snap.api_5xx_ratio.get(r)})
        return {"generated_at": lab.clock.now(), "profile": lab.manifest.profile,
                "config_digest": lab.manifest.digest, "router_answer": lab.router.authoritative_answer(),
                "regions": regions, "replication": snap.replication, "active_faults": snap.active_faults,
                "experiments": [e.to_json() for e in lab.controller.runs.values()],
                "alerts": lab.alerts.active(), "scenarios": dict(SCENARIO_HELP),
                "max_experiment_s": lab.manifest.max_experiment_s}

    # -- loop ----------------------------------------------------------------------------
    def run(self, until: float | None = None) -> None:
        while not self._stop.is_set():
            self.lab.tick(observe=False)  # the observer runs as its own process: `regionpulse observe`
            if until is not None and time.time() >= until:
                break
            self._stop.wait(0.5)

    def stop(self) -> None:
        self._stop.set()
        threads = [threading.Thread(target=s.shutdown) for s in self.servers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for s in self.servers:
            s.server_close()
        self.lab.close()

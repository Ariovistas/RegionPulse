from regionpulse.router import CSP, HealthRouter
from regionpulse.transport import InProcessEndpoint, Request, json_response


class Region:
    def __init__(self, name):
        self.name = name
        self.ready = True

    def handle(self, req):
        if req.path == "/ready":
            return json_response(200 if self.ready else 503, {"ready": self.ready})
        return json_response(200, {"served_region": self.name})


def build(clock, ttl=30):
    a, b = Region("region-a"), Region("region-b")
    ea, eb = InProcessEndpoint("a", a.handle), InProcessEndpoint("b", b.handle)
    router = HealthRouter([("region-a", ea), ("region-b", eb)], clock, check_period_s=10,
                          failure_threshold=3, answer_ttl_s=ttl)
    return router, a, b, ea, eb


def test_t08a_failover_needs_threshold_and_ttl(clock):
    router, a, b, ea, eb = build(clock)
    assert router.resolve() == "region-a"
    ea.down = True
    for _ in range(2):
        router.check_once()
        clock.advance(10)
    assert router.authoritative_answer() == "region-a"  # two failures are below the threshold of three
    router.check_once()
    assert router.authoritative_answer() == "region-b"
    assert router.resolve() == "region-a"  # cached answer still within its TTL
    clock.advance(30)
    assert router.resolve() == "region-b"
    resp = router.handle(Request("GET", "/v1/status"))
    assert resp.status == 200 and resp.headers["x-regionpulse-route"] == "region-b"


def test_cached_answer_to_dead_region_gives_typed_502(clock):
    router, a, b, ea, eb = build(clock)
    router.resolve()
    ea.down = True
    r = router.handle(Request("GET", "/v1/status"))
    assert r.status == 502 and r.headers["content-type"] == "application/problem+json"


def test_all_unhealthy_still_answers(clock):
    router, a, b, ea, eb = build(clock)
    a.ready = b.ready = False
    for _ in range(3):
        router.check_once()
    assert router.authoritative_answer() == "region-a"


def test_recovery_needs_consecutive_passes(clock):
    router, a, b, ea, eb = build(clock)
    a.ready = False
    for _ in range(3):
        router.check_once()
    a.ready = True
    router.check_once()
    router.check_once()
    assert not router.health["region-a"]["healthy"]
    router.check_once()
    assert router.health["region-a"]["healthy"]
    assert [e["healthy"] for e in router.log] == [False, True]


def test_static_shell_survives_both_apis_down_and_has_csp(clock):
    router, a, b, ea, eb = build(clock)
    ea.down = eb.down = True
    for path in ("/", "/static/app.js", "/static/status-model.js", "/static/app.css"):
        r = router.handle(Request("GET", path))
        assert r.status == 200, path
        assert r.headers["content-security-policy"] == CSP
    html = router.handle(Request("GET", "/")).body.decode()
    assert "<script>" not in html and "unsafe-inline" not in CSP


def test_operator_and_unknown_paths_are_not_routed(clock):
    router, *_ = build(clock)
    assert router.handle(Request("POST", "/operator/v1/incidents")).status == 404
    assert router.handle(Request("POST", "/v1/status")).status == 404
    assert router.handle(Request("GET", "/admin")).status == 404

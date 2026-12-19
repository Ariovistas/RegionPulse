import base64
import json
import socket
import urllib.request

import pytest

from regionpulse.lambda_adapter import event_to_request, make_handler


def test_lambda_event_round_trip(lab):
    lab.tick()
    handler = make_handler(lambda: lab.apps["region-a"])
    event = {"rawPath": "/v1/status", "requestContext": {"http": {"method": "GET"}}, "headers": {"X-Test": "1"}}
    result = handler(event, None)
    assert result["statusCode"] == 200 and json.loads(result["body"])["served_region"] == "region-a"
    req = event_to_request({"rawPath": "/x", "requestContext": {"http": {"method": "post"}},
                            "body": base64.b64encode(b"hi").decode(), "isBase64Encoded": True})
    assert req.method == "POST" and req.body == b"hi"
    assert event_to_request({"body": "x" * 20000}).body == b""


def free_port_block(n):
    for base in range(18000, 30000, 37):
        socks = []
        try:
            for i in range(n):
                s = socket.socket()
                s.bind(("127.0.0.1", base + i))
                socks.append(s)
            return base
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
    pytest.skip("no free loopback ports")


def test_live_stack_on_loopback(tmp_path):
    from pathlib import Path

    from regionpulse.config import load_manifest
    from regionpulse.live import LiveStack

    raw = json.loads((Path(__file__).parent.parent / "examples" / "local-fast.json").read_text())
    base = free_port_block(10)
    raw["local_ports"] = {"router": base, "region-a": base + 1, "region-b": base + 2, "synthetic": base + 3,
                          "admin": base + 9}
    mpath = tmp_path / "m.json"
    mpath.write_text(json.dumps(raw))
    stack = LiveStack(load_manifest(mpath), tmp_path / "data")
    try:
        stack.lab.tick(observe=False)
        token = (tmp_path / "data" / "operator.token").read_text()
        assert oct((tmp_path / "data" / "operator.token").stat().st_mode & 0o777) == "0o600"
        with urllib.request.urlopen(f"http://127.0.0.1:{base}/v1/status", timeout=5) as r:
            assert r.status == 200 and json.loads(r.read())["schema_version"]
        with urllib.request.urlopen(f"http://127.0.0.1:{base}/", timeout=5) as r:
            assert "text/html" in r.headers["content-type"]
        req = urllib.request.Request(f"http://127.0.0.1:{base + 9}/operator/v1/routing")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 403
        req.add_header("x-regionpulse-operator", token)
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.loads(r.read())["answer"] == "region-a"
    finally:
        stack.stop()
        stack.lab.close()

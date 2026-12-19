import pytest

from regionpulse.clock import SimClock
from regionpulse.config import default_local_manifest
from regionpulse.lab import Lab

T0 = 1_797_465_600 + 10 * 3600  # 2026-12-17T10:00:00Z


@pytest.fixture
def manifest():
    return default_local_manifest()


@pytest.fixture
def clock():
    return SimClock(T0)


@pytest.fixture
def lab(manifest, clock, tmp_path):
    lab = Lab(manifest, tmp_path / "lab", clock, replication_delay_s=2.0)
    lab.observer.start("local")
    yield lab
    lab.close()


def run_for(lab, seconds):
    for _ in range(seconds):
        lab.tick()
        lab.clock.advance(1)


def _free_port_block(n):
    import socket

    for base in range(20000, 60000, 37):
        socks = []
        try:
            for p in range(base, base + n):
                s = socket.socket()
                s.bind(("127.0.0.1", p))
                socks.append(s)
            return base
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
    pytest.skip("no free loopback ports")


@pytest.fixture
def live_stack(tmp_path):
    """A real LiveStack on free loopback ports (servers running in threads, real clock)."""
    import json
    from pathlib import Path

    from regionpulse.config import load_manifest
    from regionpulse.live import LiveStack

    raw = json.loads((Path(__file__).parent.parent / "examples" / "local-fast.json").read_text())
    base = _free_port_block(10)
    raw["local_ports"] = {"router": base, "region-a": base + 1, "region-b": base + 2, "synthetic": base + 3,
                          "admin": base + 9}
    mpath = tmp_path / "m.json"
    mpath.write_text(json.dumps(raw))
    stack = LiveStack(load_manifest(mpath), tmp_path / "data", seed_days=0.05)
    stack.lab.tick(observe=False)
    yield stack
    stack.stop()
    stack.lab.close()


TEST_KEY = b"test-only-hmac-key-0123456789"  # fake, for tests only


@pytest.fixture(scope="session")
def demo_run(tmp_path_factory):
    """One signed demo run shared by read-only tests. Copy the bundle before changing it."""
    from regionpulse.config import default_local_manifest
    from regionpulse.lab import run_demo

    out = tmp_path_factory.mktemp("demo")
    return run_demo(default_local_manifest(), out, log=lambda *a, **k: None, sign_key=TEST_KEY)


@pytest.fixture
def bundle_copy(demo_run, tmp_path):
    import shutil

    dst = tmp_path / "bundle"
    shutil.copytree(demo_run["bundle"], dst)
    return dst

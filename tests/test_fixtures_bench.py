"""Seeded history fixture and the read-path benchmark (plan E07)."""
import json

import pytest

from regionpulse.bench import run_bench
from regionpulse.fixtures import expected_row_count, history_rows
from regionpulse.projection import project_store
from regionpulse.store import RegionStore

END = 1_797_465_600 + 10 * 3600


def test_fixture_is_deterministic(manifest):
    a = list(history_rows(manifest, END, 0.05, seed=3))
    b = list(history_rows(manifest, END, 0.05, seed=3))
    c = list(history_rows(manifest, END, 0.05, seed=4))
    assert a == b and a != c


def test_fixture_row_count(manifest):
    assert len(list(history_rows(manifest, END, 0.2))) == expected_row_count(manifest, 0.2)


def test_fixture_rows_are_writer_shaped(manifest):
    rows = list(history_rows(manifest, END, 0.05, store_region="region-b"))
    kinds = {r[0] for r in rows}
    assert kinds == {"obs", "hb"}
    for kind, pk, _sk, owner, body, origin in rows:
        assert f"#{owner}" in pk
        assert origin == ("local" if owner == "region-b" else "replicated")
        if kind == "obs":
            assert body["result"] in ("ok", "timeout", "error") and body["config_digest"] == manifest.digest


def test_fixture_slots_end_before_end_time(manifest):
    rows = list(history_rows(manifest, END, 0.05))
    assert max(r[4]["slot_epoch"] for r in rows) < END


def test_fixture_has_outages(manifest):
    rows = list(history_rows(manifest, END, 2, incident_windows=3))
    assert any(r[4].get("result") in ("timeout", "error") for r in rows)


def test_fixture_loads_and_projects(manifest, tmp_path, clock):
    s = RegionStore(tmp_path / "a.sqlite", "region-a", clock)
    try:
        n = s.bulk_load(history_rows(manifest, clock.now(), 0.1, store_region="region-a"))
        assert n == expected_row_count(manifest, 0.1) == s.count()
        proj = project_store(manifest, s, clock.now())
        assert proj
    finally:
        s.close()


def test_bench_small_run(manifest, tmp_path):
    res = run_bench(manifest, tmp_path, days=0.05, rates=(5,), seconds=0.5, log=lambda *a, **k: None)
    saved = json.loads((tmp_path / "bench.json").read_text())
    assert saved["rows_loaded"] == expected_row_count(manifest, 0.05)
    level = saved["levels"][0]
    assert level["errors"] == 0 and level["requests"] > 0 and level["p50_ms"] <= level["p95_ms"]
    assert (tmp_path / "bench.svg").read_text().startswith("<svg")
    assert res["levels"][0]["target_rps"] == 5


@pytest.mark.parametrize("kw", [{"days": 0}, {"days": -1}, {"rates": ()}, {"rates": (0,)}, {"seconds": 0}])
def test_bench_rejects_bad_arguments(manifest, tmp_path, kw):
    args = {"days": 0.05, "rates": (5,), "seconds": 0.2, **kw}
    with pytest.raises(ValueError):
        run_bench(manifest, tmp_path, log=lambda *a, **k: None, **args)

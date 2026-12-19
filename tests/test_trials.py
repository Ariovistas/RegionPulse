"""E03-style repeated, seeded failover trials on the simulated lab."""
import json

import pytest

from regionpulse.trials import plan_trials, run_trials, summarise_trials, trials_svg


def test_plan_is_seeded(manifest):
    assert plan_trials(manifest, 10, 1) == plan_trials(manifest, 10, 1) != plan_trials(manifest, 10, 2)


def test_plan_bounds(manifest):
    for p in plan_trials(manifest, 60, 5):
        assert p["scenario"] in ("single-api", "replication-pause", "writer-halt")
        assert p["region"] in manifest.regions
        assert 0 <= p["jitter_s"] < manifest.observer_period_s
        assert p["duration_s"] <= manifest.max_experiment_s and p["duration_s"] % 10 == 0
        assert p["duration_s"] >= (60 if p["scenario"] == "single-api" else 120)


def test_plan_mix_follows_weights(manifest):
    names = [p["scenario"] for p in plan_trials(manifest, 300, 9)]
    assert names.count("single-api") > names.count("writer-halt")


@pytest.fixture(scope="module")
def small_run(tmp_path_factory):
    from regionpulse.config import default_local_manifest

    out = tmp_path_factory.mktemp("trials")
    return out, run_trials(default_local_manifest(), out, count=3, seed=7, log=lambda *a, **k: None)


def test_run_trials_writes_outputs(small_run):
    out, res = small_run
    saved = json.loads((out / "trials.json").read_text())
    assert saved["count"] == 3 and len(saved["trials"]) == 3 and saved["schema"] == "rp-trials/1"
    assert (out / "trials.svg").read_text().startswith("<svg")


def test_every_trial_measures_shared_and_both_regions(small_run):
    _, res = small_run
    for t in res["trials"]:
        targets = {r["target"] for r in t["results"]}
        assert "shared" in targets and any(x.startswith("direct:") for x in targets)


def test_recovered_intervals_are_bounded_by_observer_period(small_run):
    _, res = small_run
    for t in res["trials"]:
        for r in t["results"]:
            if r["outcome"] == "recovered":
                assert 0 < r["upper_s"] - r["lower_s"] <= 5


def test_summary_counts_add_up(small_run):
    _, res = small_run
    total = sum(v["n"] for v in res["summary"].values())
    assert total == sum(len(t["results"]) for t in res["trials"])


def test_summarise_and_svg_on_synthetic_rows():
    trials = [{"trial": 1, "scenario": "single-api", "region": "region-a", "duration_s": 60,
               "results": [{"target": "shared", "outcome": "recovered", "lower_s": 25.0, "upper_s": 30.0,
                            "verdict": "FINALIZED"}]},
              {"trial": 2, "scenario": "single-api", "region": "region-b", "duration_s": 60,
               "results": [{"target": "shared", "outcome": "no_observed_outage", "lower_s": None, "upper_s": None,
                            "verdict": "FINALIZED"}]}]
    s = summarise_trials(trials)["single-api @ shared"]
    assert s["n"] == 2 and s["upper_s_median"] == 30.0 and s["width_s_median"] == 5.0
    svg = trials_svg({"trials": trials, "seed": 1})
    assert "no observed outage" in svg and svg.endswith("</svg>")

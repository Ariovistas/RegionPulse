"""``regionpulse trials``: many short, seeded, simulated failover trials and their distribution.

Each trial is its own two-region lab on a simulated clock: a baseline, one bounded experiment with
a seeded scenario, region, start jitter and duration, then a recovery tail. Recovery intervals are
recomputed from each trial's own evidence bundle exactly as for the demo. The spread shows how the
observer cadence and health-check thresholds bound what can be measured; it is not an AWS result.
"""

from __future__ import annotations

import json
import random
import shutil
import statistics
import tempfile
from pathlib import Path
from typing import Any

from .clock import SimClock
from .evidence import compute_metrics, summarise

TRIALS_SCHEMA = "rp-trials/1"
SCENARIO_WEIGHTS = (("single-api", 3), ("replication-pause", 1), ("writer-halt", 1))


def plan_trials(manifest, count: int, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    names = [n for n, w in SCENARIO_WEIGHTS for _ in range(w)]
    plans = []
    for i in range(count):
        scenario = rng.choice(names)
        low = 60 if scenario == "single-api" else 120
        plans.append({"trial": i + 1, "scenario": scenario, "region": rng.choice(manifest.regions),
                      "jitter_s": rng.randint(0, manifest.observer_period_s - 1),
                      "duration_s": min(manifest.max_experiment_s, rng.randrange(low, 241, 10))})
    return plans


def run_trial(manifest, plan: dict[str, Any], workdir: Path) -> dict[str, Any]:
    from .lab import Lab

    start = 1_797_465_600 + plan["trial"] * 86_400
    clock = SimClock(start)
    lab = Lab(manifest, workdir / "work", clock, replication_delay_s=2.0, run_id=f"trial-{plan['trial']:03d}")
    lab.observer.start("local")
    baseline = 180 + plan["jitter_s"]
    tail = 240
    exp = None
    for t in range(baseline + plan["duration_s"] + tail + 1):
        if t == baseline:
            exp = lab.controller.draft(plan["scenario"], plan["region"], plan["duration_s"])
            approval = lab.controller.approve(exp, "trial-runner")
            lab.controller.start(exp, approval["digest"])
        lab.tick()
        clock.advance(1)
    lab.controller.complete(exp, recovered=True, note="trial window closed")
    bundle, _ = lab.export_bundle(workdir / "bundle", "simulation (trial)", [])
    lab.close()
    metrics = compute_metrics(bundle)
    return {**plan, "results": summarise(metrics)}


def run_trials(manifest, out_dir: str | Path, count: int = 12, seed: int = 2026, log=print) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    trials = []
    for plan in plan_trials(manifest, count, seed):
        tmp = Path(tempfile.mkdtemp(prefix="rp-trial-"))
        try:
            res = run_trial(manifest, plan, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        trials.append(res)
        shared = next((r for r in res["results"] if r["target"] == "shared"), None)
        log(f"trial {plan['trial']:>2}: {plan['scenario']:<17} {plan['region']} {plan['duration_s']:>3}s "
            f"-> shared {shared['outcome'] if shared else 'n/a'}"
            + (f" ({shared['lower_s']:.0f}s, {shared['upper_s']:.0f}s]" if shared and shared["upper_s"] is not None else ""))
    summary = summarise_trials(trials)
    result = {"schema": TRIALS_SCHEMA, "seed": seed, "count": count, "trials": trials, "summary": summary,
              "note": "simulated two-region lab on a simulated clock; not an AWS measurement"}
    (out / "trials.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (out / "trials.svg").write_text(trials_svg(result), encoding="utf-8")
    return result


def summarise_trials(trials: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, Any]] = {}
    for t in trials:
        for r in t["results"]:
            key = f"{t['scenario']} @ {r['target'].split(':')[0]}"
            b = by.setdefault(key, {"n": 0, "outcomes": {}, "upper_s": [], "lower_s": [], "verdicts": {}})
            b["n"] += 1
            b["outcomes"][r["outcome"]] = b["outcomes"].get(r["outcome"], 0) + 1
            b["verdicts"][r["verdict"]] = b["verdicts"].get(r["verdict"], 0) + 1
            if r["outcome"] == "recovered":
                b["upper_s"].append(r["upper_s"])
                b["lower_s"].append(r["lower_s"])
    out = {}
    for key, b in sorted(by.items()):
        ups = sorted(b["upper_s"])
        out[key] = {"n": b["n"], "outcomes": b["outcomes"], "verdicts": b["verdicts"],
                    "upper_s_median": statistics.median(ups) if ups else None,
                    "upper_s_max": ups[-1] if ups else None,
                    "width_s_median": statistics.median([u - lo for u, lo in zip(b["upper_s"], b["lower_s"])])
                    if ups else None}
    return out


def trials_svg(result: dict[str, Any]) -> str:
    """One row per trial and measured target: recovery bracket (lower, upper] against fault duration."""
    rows = [(t, r) for t in result["trials"] for r in t["results"] if r["target"] == "shared"]
    width, left, row_h = 860, 250, 20
    height = row_h * len(rows) + 88
    top = max([r["upper_s"] or 0 for _, r in rows] + [t["duration_s"] for t, _ in rows] + [60]) * 1.1
    sx = (width - left - 30) / top
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="Simulated failover trials" font-family="system-ui, sans-serif" font-size="12">',
             '<rect width="100%" height="100%" fill="#ffffff"/>',
             f'<text x="10" y="18" font-weight="600">{len(rows)} seeded failover trials, recovery seen on the shared '
             f'hostname (seed {result["seed"]})</text>']
    colors = {"single-api": "#1971c2", "replication-pause": "#2f9e44", "writer-halt": "#e8590c"}
    for i, (t, r) in enumerate(rows):
        y = 34 + i * row_h
        parts.append(f'<text x="10" y="{y + 12}">#{t["trial"]:<2} {t["scenario"]} {t["region"]} ({t["duration_s"]}s)</text>')
        parts.append(f'<line x1="{left}" x2="{left + t["duration_s"] * sx:.1f}" y1="{y + 8}" y2="{y + 8}" '
                     'stroke="#ced4da" stroke-width="6"><title>fault duration</title></line>')
        if r["outcome"] == "recovered":
            x0, x1 = left + r["lower_s"] * sx, left + r["upper_s"] * sx
            parts.append(f'<rect x="{x0:.1f}" y="{y + 2}" width="{max(3.0, x1 - x0):.1f}" height="12" '
                         f'fill="{colors.get(t["scenario"], "#495057")}"><title>({r["lower_s"]:.0f}s, '
                         f'{r["upper_s"]:.0f}s]</title></rect>')
        else:
            parts.append(f'<text x="{left + 4}" y="{y + 12}" fill="#868e96">{r["outcome"].replace("_", " ")}</text>')
    axis = height - 44
    parts.append(f'<line x1="{left}" x2="{width - 30}" y1="{axis}" y2="{axis}" stroke="#adb5bd"/>')
    for sec in range(0, int(top) + 1, 60):
        parts.append(f'<text x="{left + sec * sx:.1f}" y="{axis + 14}" text-anchor="middle" fill="#495057">{sec}s</text>')
    parts.append(f'<text x="10" y="{height - 6}" fill="#495057">grey bar = fault window; coloured box = recovery '
                 'interval (lower, upper] after activation</text></svg>')
    return "".join(parts)

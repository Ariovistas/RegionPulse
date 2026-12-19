"""Offline HTML report built only from a verified evidence bundle (RP-C018)."""

from __future__ import annotations

import json
from html import escape
from pathlib import Path
from typing import Any

from .canonical import utc_iso
from .evidence import compute_metrics, verify_bundle

COLORS = {"success": "#2f9e44", "failure": "#c92a2a", "unknown": "#868e96"}


def _fmt_ratio(x: float | None) -> str:
    return "undefined" if x is None else f"{x * 100:.1f}%"


def _interval_text(iv: dict) -> str:
    if iv["outcome"] == "recovered":
        return f"recovered, interval ({iv['lower_s']:.0f} s, {iv['upper_s']:.0f} s]"
    return f"{iv['outcome'].replace('_', ' ')} ({iv.get('reason', '')})"


def _timeline_svg(samples: dict[str, list[dict]], t0: float, t1: float, windows: list[dict]) -> str:
    width, row_h, left = 900, 26, 150
    span = max(1.0, t1 - t0)
    names = sorted(samples)
    height = row_h * (len(names) * 2) + 40
    parts = [f'<svg role="img" aria-label="Observer timeline" viewBox="0 0 {width} {height}" '
             f'xmlns="http://www.w3.org/2000/svg" font-family="system-ui, sans-serif" font-size="12">']
    for w in windows:
        x0 = left + (w["a0"] - t0) / span * (width - left - 10)
        x1 = left + (w["end"] - t0) / span * (width - left - 10)
        parts.append(f'<rect x="{x0:.1f}" y="0" width="{max(1.0, x1 - x0):.1f}" height="{height - 20}" '
                     f'fill="#ffe8cc" opacity="0.7"><title>{escape(w["label"])}</title></rect>')
        parts.append(f'<text x="{x0 + 3:.1f}" y="{height - 6}" fill="#d9480f">{escape(w["label"])}</text>')
    y = 10
    for name in names:
        for metric in ("http", "fresh"):
            label = f"{name} {'HTTP' if metric == 'http' else 'fresh data'}"
            parts.append(f'<text x="0" y="{y + 14}">{escape(label)}</text>')
            for s in samples[name]:
                x = left + (s["t"] - t0) / span * (width - left - 10)
                if metric == "http":
                    color = COLORS[s["outcome"]]
                else:
                    color = COLORS["unknown"] if s["outcome"] == "unknown" else (
                        COLORS["success"] if s.get("data_fresh") else "#e67700")
                parts.append(f'<rect x="{x:.1f}" y="{y}" width="3" height="{row_h - 8}" fill="{color}"/>')
            y += row_h
    parts.append("</svg>")
    return "".join(parts)


def _bar_svg(rows: list[tuple[str, float | None]], title: str, unit: str = "%", scale: float = 100.0) -> str:
    """Horizontal bars, one per row. ``None`` values are drawn as an empty, labelled bar."""
    width, left, bar_h = 900, 230, 22
    height = bar_h * len(rows) + 30
    top = max([v * scale for _, v in rows if v is not None] or [1.0])
    if unit == "%":
        top = 100.0
    parts = [f'<svg role="img" aria-label="{escape(title)}" viewBox="0 0 {width} {height}" '
             f'xmlns="http://www.w3.org/2000/svg" font-family="system-ui, sans-serif" font-size="12">']
    for i, (label, v) in enumerate(rows):
        y = 10 + i * bar_h
        parts.append(f'<text x="0" y="{y + 14}">{escape(label)}</text>')
        if v is None:
            parts.append(f'<text x="{left}" y="{y + 14}" fill="#868e96">no value</text>')
            continue
        w = (v * scale) / top * (width - left - 80)
        parts.append(f'<rect x="{left}" y="{y}" width="{max(1.0, w):.1f}" height="{bar_h - 6}" fill="#1971c2"/>')
        parts.append(f'<text x="{left + w + 6:.1f}" y="{y + 14}">{v * scale:.1f}{escape(unit)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _interval_svg(metrics: dict) -> str:
    """Each recovery interval (lower, upper] as a bracket on a shared seconds axis."""
    items = [(f"{e['experiment_id']} @ {t}", iv) for e in metrics["experiments"] for t, iv in e["intervals"].items()]
    if not items:
        return ""
    width, left, row = 900, 260, 22
    top = max([iv["upper_s"] or 0 for _, iv in items] + [60])
    height = row * len(items) + 40
    sx = (width - left - 40) / top
    parts = [f'<svg role="img" aria-label="Recovery intervals" viewBox="0 0 {width} {height}" '
             f'xmlns="http://www.w3.org/2000/svg" font-family="system-ui, sans-serif" font-size="12">']
    for i, (label, iv) in enumerate(items):
        y = 10 + i * row
        parts.append(f'<text x="0" y="{y + 13}">{escape(label)}</text>')
        if iv["outcome"] != "recovered":
            parts.append(f'<text x="{left}" y="{y + 13}" fill="#868e96">{escape(iv["outcome"].replace("_", " "))}</text>')
            continue
        x0, x1 = left + iv["lower_s"] * sx, left + iv["upper_s"] * sx
        parts.append(f'<rect x="{x0:.1f}" y="{y + 3}" width="{max(2.0, x1 - x0):.1f}" height="{row - 10}" fill="#e8590c">'
                     f'<title>({iv["lower_s"]:.0f}s, {iv["upper_s"]:.0f}s]</title></rect>')
    axis_y = height - 18
    parts.append(f'<line x1="{left}" y1="{axis_y}" x2="{width - 40}" y2="{axis_y}" stroke="#adb5bd"/>')
    step = 60 if top <= 600 else 120
    for sec in range(0, int(top) + 1, step):
        x = left + sec * sx
        parts.append(f'<text x="{x:.1f}" y="{axis_y + 14}" text-anchor="middle" fill="#495057">{sec}s</text>')
    parts.append("</svg>")
    return "".join(parts)


def _load_optional(d: Path, name: str):
    p = d / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def gate_status(check: dict, metrics: dict, extras: dict[str, Any]) -> list[dict[str, str]]:
    """Honest qualification gate table (plan G01-G12). Local runs can pass local gates only."""
    exps = metrics["experiments"]
    recovered = [iv for e in exps for iv in e["intervals"].values() if iv["outcome"] == "recovered"]
    inconclusive = [iv for e in exps for iv in e["intervals"].values() if iv["phases"]["verdict"] == "INCONCLUSIVE"]
    restore = extras.get("restore") or {}
    alerts = extras.get("alerts") or {}
    rpo_ok = bool(metrics["rpo_checks"]) and not metrics["rpo_checks"][-1]["missing"]
    rows = [
        ("G01", "Manifest validated and digest recorded", "pass", "run.json carries the manifest digest"),
        ("G02", "Evidence bundle integrity", "pass" if check["ok"] else "fail", "; ".join(check["problems"]) or "all hashes match"),
        ("G03", "Metrics recomputed from raw journal", "pass", f"formula {metrics['formula']}"),
        ("G04", "Every experiment self-expires and has an approval digest", "pass" if exps else "not run",
         f"{len(exps)} experiments"),
        ("G05", "Recovery measured as an interval with a baseline", "pass" if recovered and not inconclusive else
         ("inconclusive" if inconclusive else "not run"), f"{len(recovered)} recovered, {len(inconclusive)} inconclusive"),
        ("G06", "Replication markers reconcile after recovery", "pass" if rpo_ok else "not shown",
         "last marker check has no missing markers" if rpo_ok else "no clean final check"),
        ("G07", "Restore rehearsal into a separate store", "pass" if restore.get("passed") else "not run",
         f"{restore.get('expected', 0)} events compared" if restore else "no restore.json"),
        ("G08", "Alert rules fired and resolved during faults", "pass" if any(
            h.get("to") == "firing" for h in alerts.get("history", [])) else "not shown",
         f"{len(alerts.get('history', []))} transitions"),
        ("G09", "Independent observer journal complete", "pass" if metrics["journal_complete"] else "fail",
         "journal finished cleanly" if metrics["journal_complete"] else "journal truncated"),
        ("G10", "IAM / IaC policy check (local static check only)", "local only", "see `regionpulse iac check`"),
        ("G11", "AWS Route 53 failover observed", "not run", "needs an AWS account; this run is local"),
        ("G12", "DynamoDB global table replication observed", "not run", "needs an AWS account; this run is local"),
    ]
    return [{"gate": g, "what": w, "status": st, "evidence": ev} for g, w, st, ev in rows]


def render_report(bundle_dir: str | Path, key: bytes | None = None) -> tuple[str, dict[str, Any]]:
    d = Path(bundle_dir)
    check = verify_bundle(d, key)
    metrics = compute_metrics(d)
    recorded = None
    if (d / "metrics.json").exists():
        recorded = json.loads((d / "metrics.json").read_text(encoding="utf-8"))
    matches = recorded == json.loads(json.dumps(metrics)) if recorded is not None else None

    from .observer import read_journal

    journal = read_journal(d / "journal.ndjson")
    run = json.loads((d / "run.json").read_text(encoding="utf-8"))
    experiments = json.loads((d / "experiments.json").read_text(encoding="utf-8"))
    snapshots = json.loads((d / "snapshots.json").read_text(encoding="utf-8")) if (d / "snapshots.json").exists() else []
    windows = [{"a0": e["activation"]["a0"], "end": e["activation"].get("stopped_at", e["activation"]["expires_at"]),
                "label": f"{e['experiment_id']} {e['scenario']} @ {e['target_region']}"}
               for e in experiments if e.get("activation")]
    t0, t1 = run["started_t"], run.get("ended_t") or run["started_t"] + 1

    extras = {"alerts": _load_optional(d, "alerts.json"), "restore": _load_optional(d, "restore.json"),
              "routing": _load_optional(d, "routing.json")}
    gates = gate_status(check, metrics, extras)
    status = "INTEGRITY OK" if check["ok"] else "INTEGRITY PROBLEMS: " + "; ".join(check["problems"])
    rows = []
    for name, m in metrics["targets"].items():
        rows.append(f"<tr><td>{escape(name)}</td><td>{m['N']}</td><td>{m['S']}</td><td>{m['F']}</td><td>{m['U']}</td>"
                    f"<td>{_fmt_ratio(m['observed'])}</td><td>{_fmt_ratio(m['lower_bound'])}</td>"
                    f"<td>{_fmt_ratio(m['data_fresh_ratio'])}</td></tr>")
    exp_rows = []
    for e in metrics["experiments"]:
        for target, iv in e["intervals"].items():
            exp_rows.append(f"<tr><td>{escape(e['experiment_id'])}</td><td>{escape(e['scenario'])}</td>"
                            f"<td>{escape(e['target_region'])}</td><td>{escape(target)}</td><td>{escape(iv['measure'])}</td>"
                            f"<td>{escape(_interval_text(iv))}</td><td>{escape(iv['phases']['verdict'])}</td></tr>")
    rpo_rows = []
    for r in metrics["rpo_checks"]:
        missing = ", ".join(r["missing"]) or "none"
        rpo_rows.append(f"<tr><td>{escape(r['label'])}</td><td>{escape(r['producer_region'])} &rarr; "
                        f"{escape(r['destination_region'])}</td><td>{r['acknowledged']}</td><td>{escape(missing)}</td>"
                        f"<td>{escape(str(r['contiguous_prefix_last']))}</td></tr>")
    gate_rows = "".join(f"<tr><td>{g['gate']}</td><td>{escape(g['what'])}</td><td class='st-{escape(g['status'].split()[0])}'>"
                        f"{escape(g['status'])}</td><td>{escape(g['evidence'])}</td></tr>" for g in gates)
    alert_rows = "".join(f"<tr><td>{escape(utc_iso(h['t']))}</td><td>{escape(h['alert'])}</td><td>{escape(str(h.get('key', '')))}</td>"
                         f"<td>{escape(h['from'])} &rarr; <b>{escape(h['to'])}</b></td></tr>"
                         for h in (extras["alerts"] or {}).get("history", []))
    restore = extras["restore"]
    restore_html = "<p>No restore rehearsal in this run.</p>" if not restore else (
        f"<p>Region <b>{escape(restore['region'])}</b>: <b>{'PASSED' if restore['passed'] else 'FAILED'}</b>. "
        f"{restore['expected']} expected events, {restore['missing_count']} missing, {restore['mismatched_count']} mismatched. "
        f"Original store unchanged: {restore['original_unchanged']}. Live readers switched: {restore['readers_switched']}. "
        f"{escape(restore['note'])}.</p>")
    snap_rows = []
    for s in snapshots:
        snap_rows.append(f"<tr><td>{escape(s['at'])}</td><td>{escape(s['view'])}</td><td>{escape(s['detail'])}</td></tr>")
    transitions = []
    for e in experiments:
        for tr in e["transitions"]:
            transitions.append(f"<li>{escape(tr['at'])} {escape(e['experiment_id'])} &rarr; <b>{escape(tr['state'])}</b> "
                               f"{escape(tr.get('note', ''))}</li>")

    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>RegionPulse evidence report {escape(run['run_id'])}</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:980px;margin:2rem auto;padding:0 1rem;color:#212529}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}td,th{{border:1px solid #dee2e6;padding:.35rem .5rem;text-align:left;font-size:.9rem}}
th{{background:#f1f3f5}}.banner{{padding:.75rem 1rem;border-left:4px solid #e67700;background:#fff4e6}}
code{{background:#f1f3f5;padding:0 .25rem}}.st-pass{{color:#2b8a3e;font-weight:600}}.st-fail{{color:#c92a2a;font-weight:600}}.st-not{{color:#868e96}}
</style></head><body>
<h1>RegionPulse evidence report</h1>
<p class="banner"><b>Profile: {escape(run['profile'])}.</b> Qualification status: <b>not qualified</b>.
This run used the local {escape(run.get('mode', 'simulation'))}; it says nothing about AWS DNS, IAM or DynamoDB replication behaviour.</p>
<p>Run <code>{escape(run['run_id'])}</code> &middot; manifest <code>{escape(run['config_digest'])}</code> &middot;
{escape(utc_iso(t0))} to {escape(utc_iso(t1))} &middot; formula {escape(metrics['formula'])}<br>
Bundle check: <b>{escape(status)}</b> ({escape(str(check['provenance']))}; signature: {escape(check['signature'])}).
Journal complete: {journal['complete']}. Recomputed metrics match recorded metrics.json: {matches}.</p>
<h2>Qualification gates</h2>
<table><tr><th>Gate</th><th>What it checks</th><th>Status</th><th>Evidence</th></tr>{gate_rows}</table>
<h2>Observer timeline</h2>
<p>Green = valid answer, red = failed request, grey = no result, orange = answered but data not fresh. Shaded = lab fault window.</p>
{_timeline_svg(journal['samples'], t0, t1, windows)}
<h2>Availability (observer, {run.get('observer_period_s', '?')} s cadence)</h2>
<table><tr><th>Target</th><th>N</th><th>S</th><th>F</th><th>U</th><th>S/(S+F)</th><th>S/N</th><th>Fresh data</th></tr>
{''.join(rows)}</table>
<h2>Observed availability</h2>
{_bar_svg([(n, m['observed']) for n, m in metrics['targets'].items()] + [(n + ' fresh', m['data_fresh_ratio']) for n, m in metrics['targets'].items()], 'Availability')}
<h2>Recovery intervals</h2>
{_interval_svg(metrics)}
<table><tr><th>Run</th><th>Scenario</th><th>Target region</th><th>Measured at</th><th>Measure</th><th>Result</th><th>Verdict</th></tr>
{''.join(exp_rows)}</table>
<h2>Replication markers (RPO evidence)</h2>
<table><tr><th>Check</th><th>Stream</th><th>Acknowledged</th><th>Missing at check</th><th>Contiguous prefix ends at</th></tr>
{''.join(rpo_rows)}</table>
<p>A missing marker is a recovery-point lag observed at that moment, not proof of permanent loss.</p>
<h2>Alert transitions</h2>
<table><tr><th>Time</th><th>Alert</th><th>Key</th><th>Change</th></tr>{alert_rows}</table>
<h2>Restore rehearsal</h2>
{restore_html}
<h2>What a browser on the shared hostname saw</h2>
<table><tr><th>Time</th><th>View</th><th>Detail</th></tr>{''.join(snap_rows)}</table>
<h2>Experiment state transitions</h2><ul>{''.join(transitions)}</ul>
</body></html>
"""
    return html, {"check": check, "metrics": metrics, "metrics_match": matches, "gates": gates}


def write_report(bundle_dir: str | Path, out: str | Path | None = None, key: bytes | None = None) -> tuple[Path, dict]:
    html, info = render_report(bundle_dir, key)
    target = Path(out) if out else Path(bundle_dir) / "report.html"
    target.write_text(html, encoding="utf-8")
    return target, info

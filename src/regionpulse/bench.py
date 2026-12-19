"""``regionpulse bench``: read-path latency on a seeded history fixture, over real loopback HTTP.

Loads ``days`` of synthetic history into one regional store (30 days, 60 s slots, two services and
two regions = 172,800 observation rows plus heartbeats), serves that region's public API on an
ephemeral 127.0.0.1 port, and sends an open-loop request mix at each target rate. Results are
latency percentiles measured on this machine: a property of the local build, not of AWS.
"""

from __future__ import annotations

import json
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .api import RegionApp
from .clock import SimClock
from .fixtures import expected_row_count, history_rows
from .store import RegionStore
from .transport import HttpEndpoint, Request

BENCH_SCHEMA = "rp-bench/1"


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    vs = sorted(values)
    return round(vs[min(len(vs) - 1, max(0, int(round(q * (len(vs) - 1)))))], 3)


def run_level(ep, paths: list[Request], rate: int, seconds: float) -> dict[str, Any]:
    """Open-loop load: request i is sent at start + i/rate, whatever earlier requests are doing."""
    latencies: list[float] = []
    errors = 0
    lock = threading.Lock()
    total = max(1, int(rate * seconds))

    def one(i: int) -> None:
        nonlocal errors
        t = time.perf_counter()
        try:
            ok = ep.request(paths[i % len(paths)], timeout=5).status == 200
        except Exception:
            ok = False
        dt = (time.perf_counter() - t) * 1000
        with lock:
            if ok:
                latencies.append(dt)
            else:
                errors += 1

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=16) as pool:
        for i in range(total):
            delay = start + i / rate - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one, i)
    elapsed = time.perf_counter() - start
    return {"target_rps": rate, "requests": total, "errors": errors, "achieved_rps": round(total / elapsed, 1),
            "p50_ms": _pct(latencies, 0.50), "p95_ms": _pct(latencies, 0.95), "p99_ms": _pct(latencies, 0.99),
            "mean_ms": round(statistics.fmean(latencies), 3) if latencies else None}


def run_bench(manifest, out_dir: str | Path, days: float = 30, rates: tuple[int, ...] = (10, 25, 50),
              seconds: float = 5.0, seed: int = 7, log=print) -> dict[str, Any]:
    from .live import serve  # imported here so the module stays importable without sockets

    if not days > 0 or not rates or any(r <= 0 for r in rates) or not seconds > 0:
        raise ValueError("days, seconds and every rate must be positive")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    end_t = 1_797_465_600 + 12 * 3600
    clock = SimClock(end_t)
    region = manifest.regions[0]
    with tempfile.TemporaryDirectory() as tmp:
        store = RegionStore(Path(tmp) / "bench.sqlite", region, clock)
        t0 = time.perf_counter()
        loaded = store.bulk_load(history_rows(manifest, end_t, days, seed=seed, store_region=region))
        load_s = time.perf_counter() - t0
        log(f"fixture: {loaded} rows ({days:g} days) loaded in {load_s:.1f}s")
        app = RegionApp(region, manifest, store, clock)
        httpd = serve(app.handle, 0)
        port = httpd.server_address[1]
        ep = HttpEndpoint("bench", "127.0.0.1", port)
        paths = [Request("GET", "/v1/status")]
        for svc in manifest.services:
            for r in manifest.regions:
                paths.append(Request("GET", f"/v1/services/{svc}/history", {"region": r, "limit": "30"}))
        levels = []
        try:
            for rate in rates:
                lvl = run_level(ep, paths, rate, seconds)
                levels.append(lvl)
                log(f"  {rate:>3} rps: p50 {lvl['p50_ms']} ms  p95 {lvl['p95_ms']} ms  p99 {lvl['p99_ms']} ms  "
                    f"errors {lvl['errors']}/{lvl['requests']}")
        finally:
            httpd.shutdown()
            httpd.server_close()
            store.close()
    result = {"schema": BENCH_SCHEMA, "days": days, "rows_loaded": loaded,
              "rows_expected": expected_row_count(manifest, days), "load_seconds": round(load_s, 2),
              "seconds_per_level": seconds, "request_mix": [p.target for p in paths], "levels": levels,
              "note": "loopback HTTP on this machine with SQLite; not an AWS measurement"}
    (out / "bench.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (out / "bench.svg").write_text(bench_svg(result), encoding="utf-8")
    return result


def bench_svg(result: dict[str, Any]) -> str:
    levels = result["levels"]
    width, height, left, bottom = 720, 320, 60, 40
    top = max([lv[k] or 0 for lv in levels for k in ("p50_ms", "p95_ms", "p99_ms")] + [1.0]) * 1.15
    group_w = (width - left - 20) / max(1, len(levels))
    colors = {"p50_ms": "#1971c2", "p95_ms": "#e8590c", "p99_ms": "#c92a2a"}
    plot_h = height - bottom - 30
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="Read latency by request rate" font-family="system-ui, sans-serif" font-size="12">',
             '<rect width="100%" height="100%" fill="#ffffff"/>',
             f'<text x="{left}" y="18" font-weight="600">Read latency on {result["rows_loaded"]:,} rows '
             f'(loopback, SQLite)</text>']
    for i in range(5):
        v = top * i / 4
        y = 30 + plot_h - plot_h * i / 4
        parts.append(f'<line x1="{left}" x2="{width - 20}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e9ecef"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" fill="#495057">{v:.1f}</text>')
    for gi, lv in enumerate(levels):
        gx = left + gi * group_w + 20
        bw = (group_w - 40) / 3
        for bi, k in enumerate(("p50_ms", "p95_ms", "p99_ms")):
            v = lv[k] or 0
            h = plot_h * v / top
            x = gx + bi * bw
            parts.append(f'<rect x="{x:.1f}" y="{30 + plot_h - h:.1f}" width="{bw - 4:.1f}" height="{h:.1f}" '
                         f'fill="{colors[k]}"><title>{k[:3]} {v} ms</title></rect>')
        parts.append(f'<text x="{gx + (group_w - 40) / 2:.1f}" y="{height - bottom + 18}" text-anchor="middle">'
                     f'{lv["target_rps"]} req/s</text>')
    for i, (k, c) in enumerate(colors.items()):
        parts.append(f'<rect x="{width - 220 + i * 66}" y="9" width="10" height="10" fill="{c}"/>'
                     f'<text x="{width - 206 + i * 66}" y="18">{k[:3]}</text>')
    parts.append(f'<text x="14" y="{30 + plot_h / 2:.0f}" transform="rotate(-90 14 {30 + plot_h / 2:.0f})" '
                 'text-anchor="middle" fill="#495057">ms</text></svg>')
    return "".join(parts)

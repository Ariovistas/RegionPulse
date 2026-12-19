"""RP-C018: evidence bundle, verification and recomputation of metrics.

A bundle is a flat directory of raw evidence files plus ``bundle.json`` listing each file's SHA-256.
Hashes prove integrity only. A bundle can also carry ``bundle.sig``: an HMAC-SHA256 over the exact
``bundle.json`` bytes, made with a key the operator holds. That shows the bundle came from someone
holding the key; it is still not public-key provenance, and the report says so.
Metrics are always recomputed from the raw journal and marker lists, never trusted from metrics.json.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from .canonical import canonical_json, sha256_hex, utc_iso
from .metrics import FORMULA_VERSION, availability, marker_gaps, observer_phases, recovery_interval
from .observer import read_journal

EVIDENCE_SCHEMA = "rp-evidence/2"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ZIP_FILES = 64
MAX_ZIP_TOTAL = 64 * 1024 * 1024
REQUIRED = ("run.json", "manifest.json", "journal.ndjson", "experiments.json", "markers.json")


# Which observer target, and which measure, show whether each scenario recovered.
SCENARIO_MEASURES = {
    "single-api": lambda target, other: {f"direct:{target}": "http", "shared": "http"},
    "replication-pause": lambda target, other: {f"direct:{other}": "freshness", "shared": "freshness"},
    "writer-halt": lambda target, other: {f"direct:{target}": "freshness", f"direct:{other}": "freshness",
                                          "shared": "freshness"},
}


class BundleError(ValueError):
    pass


def sign_listing(listing_bytes: bytes, key: bytes) -> str:
    return "hmac-sha256:" + hmac.new(key, listing_bytes, hashlib.sha256).hexdigest()


def _safe_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and ".." not in name


def write_bundle(directory: str | Path, files: dict[str, bytes], run: dict, sign_key: bytes | None = None) -> Path:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    listing = {}
    for name, data in sorted(files.items()):
        if not _safe_name(name) or name in ("bundle.json", "bundle.sig"):
            raise BundleError(f"refusing file name {name!r}")
        (d / name).write_bytes(data)
        listing[name] = {"sha256": sha256_hex(data), "bytes": len(data)}
    signed = sign_key is not None
    provenance = ("keyed: bundle.sig is an HMAC made with an operator-held key; it shows integrity and "
                  "possession of that key, not public-key provenance") if signed else \
        "unsigned: hashes show integrity, not who produced the bundle"
    manifest = {"schema_version": 1, "evidence_schema": EVIDENCE_SCHEMA, "run_id": run["run_id"],
                "profile": run["profile"], "files": listing, "provenance": provenance}
    listing_bytes = canonical_json(manifest) + b"\n"
    (d / "bundle.json").write_bytes(listing_bytes)
    sig = d / "bundle.sig"
    if signed:
        sig.write_text(sign_listing(listing_bytes, sign_key) + "\n", encoding="utf-8")
    elif sig.exists():
        sig.unlink()
    return d


def verify_bundle(directory: str | Path, key: bytes | None = None) -> dict[str, Any]:
    d = Path(directory)
    try:
        listing_bytes = (d / "bundle.json").read_bytes()
        manifest = json.loads(listing_bytes.decode("utf-8"))
    except FileNotFoundError:
        raise BundleError("bundle.json is missing") from None
    except ValueError:
        raise BundleError("bundle.json is not valid JSON") from None
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise BundleError("bundle.json has no file list")
    problems = []
    for name, meta in files.items():
        if not _safe_name(name):
            raise BundleError(f"unsafe path in bundle: {name!r}")
        p = d / name
        if p.is_symlink():
            raise BundleError(f"symlink in bundle: {name!r}")
        if not p.is_file():
            problems.append(f"{name}: missing")
            continue
        if p.stat().st_size > MAX_FILE_BYTES:
            raise BundleError(f"{name} is larger than the {MAX_FILE_BYTES} byte cap")
        data = p.read_bytes()
        if sha256_hex(data) != meta.get("sha256"):
            problems.append(f"{name}: hash mismatch")
    for req in REQUIRED:
        if req not in files:
            problems.append(f"{req}: not listed")
    unlisted = sorted(p.name for p in d.iterdir() if p.is_file() and p.name not in files
                      and p.name not in ("bundle.json", "bundle.sig", "report.html"))
    signature = "absent"
    sig_path = d / "bundle.sig"
    if sig_path.exists():
        if key is None:
            signature = "present, not checked (no key given)"
        else:
            good = hmac.compare_digest(sig_path.read_text(encoding="utf-8").strip(), sign_listing(listing_bytes, key))
            signature = "valid" if good else "INVALID"
            if not good:
                problems.append("bundle.sig: does not match bundle.json for this key")
    elif key is not None:
        problems.append("bundle.sig: missing, but a key was given")
    return {"ok": not problems, "problems": problems, "run_id": manifest.get("run_id"),
            "profile": manifest.get("profile"), "provenance": manifest.get("provenance"),
            "evidence_schema": manifest.get("evidence_schema", "rp-evidence/1"),
            "signature": signature, "unlisted_files": unlisted}


def _series(samples: list[dict], kind: str) -> list[tuple[float, str]]:
    if kind == "http":
        return [(s["t"], s["outcome"]) for s in samples]
    return [(s["t"], "unknown" if s["outcome"] == "unknown" else ("success" if s.get("data_fresh") else "failure"))
            for s in samples]


def _pct(values: list, q: float):
    if not values:
        return None
    return values[min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))]


def compute_metrics(directory: str | Path) -> dict[str, Any]:
    d = Path(directory)
    run = json.loads((d / "run.json").read_text(encoding="utf-8"))
    journal = read_journal(d / "journal.ndjson")
    experiments = json.loads((d / "experiments.json").read_text(encoding="utf-8"))
    markers = json.loads((d / "markers.json").read_text(encoding="utf-8"))
    sustain = run.get("sustained_successes", 3)

    targets = {}
    for target, samples in sorted(journal["samples"].items()):
        av = availability(s["outcome"] for s in samples)
        fresh = sum(1 for s in samples if s.get("data_fresh"))
        lat = sorted(s["elapsed_ms"] for s in samples if isinstance(s.get("elapsed_ms"), (int, float)))
        targets[target] = {**av, "data_fresh": fresh,
                           "data_fresh_ratio": (fresh / av["N"]) if av["N"] else None,
                           "latency_ms_p50": _pct(lat, 0.50), "latency_ms_p95": _pct(lat, 0.95)}

    runs = []
    ordered = sorted((e for e in experiments if e.get("activation")), key=lambda e: e["activation"]["a0"])
    end_t = run.get("ended_t")
    boundaries = sorted([e["activation"]["a0"] for e in ordered] + [ev["t"] for ev in run.get("lab_events", [])])
    for exp in ordered:
        act = exp["activation"]
        # Measure each experiment only until the next experiment or lab event starts.
        window_end = next((b for b in boundaries if b > act["a0"]), end_t)
        prev_boundary = max((b for b in boundaries if b < act["a0"]), default=None)
        res = {"window_end_t": window_end, "experiment_id": exp["experiment_id"], "scenario": exp["scenario"],
               "target_region": exp["target_region"], "activation": act, "intervals": {}}
        other = next((r for r in run["regions"] if r != exp["target_region"]), exp["target_region"])
        measures = SCENARIO_MEASURES.get(exp["scenario"], SCENARIO_MEASURES["single-api"])
        for target, kind in measures(exp["target_region"], other).items():
            all_samples = journal["samples"].get(target, [])
            samples = [s for s in all_samples if window_end is None or s["t"] < window_end]
            iv = recovery_interval(_series(samples, kind), act.get("a0"), act.get("a1"), sustain)
            baseline = [s for s in all_samples
                        if s["t"] < act["a0"] and (prev_boundary is None or s["t"] >= prev_boundary)]
            res["intervals"][target] = {"measure": kind, **iv,
                                        "phases": observer_phases(_series(baseline, kind), iv, sustain)}
        runs.append(res)

    rpo = []
    for check in markers.get("checks", []):
        expected = set(check["expected"])
        acks = [a for a in markers["acks"].get(check["producer_region"], []) if a["marker_id"] in expected]
        gaps = marker_gaps(acks, set(check["present"]), check["t"])
        rpo.append({"label": check["label"], "producer_region": check["producer_region"],
                    "destination_region": check["destination_region"], **gaps})

    return {"formula": FORMULA_VERSION, "evidence_schema": EVIDENCE_SCHEMA, "run_id": run["run_id"],
            "profile": run["profile"], "observer_period_s": run.get("observer_period_s"),
            "journal_complete": journal["complete"], "truncated_final_line": journal["truncated_final_line"],
            "targets": targets, "experiments": runs, "rpo_checks": rpo}


def _csv_cell(v: Any) -> Any:
    """Neutralise spreadsheet formulas in text cells (CSV injection)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def export_csv(metrics: dict[str, Any], run: dict[str, Any]) -> dict[str, bytes]:
    """CSV views of the recomputed metrics. Every row carries the run id and the manifest digest."""
    ident = {"run_id": run["run_id"], "config_digest": run.get("config_digest", "")}
    out: dict[str, bytes] = {}

    def write(name: str, header: list[str], rows: list[dict]) -> None:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["run_id", "config_digest", *header], lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({**ident, **{k: _csv_cell(r.get(k)) for k in header}})
        out[name] = buf.getvalue().encode("utf-8")

    write("availability.csv", ["target", "N", "S", "F", "U", "observed", "lower_bound", "data_fresh_ratio",
                               "latency_ms_p50", "latency_ms_p95"],
          [{"target": t, **v} for t, v in metrics["targets"].items()])
    rows = []
    for e in metrics["experiments"]:
        for target, iv in e["intervals"].items():
            rows.append({"experiment_id": e["experiment_id"], "scenario": e["scenario"],
                         "target_region": e["target_region"], "measured_at": target, "measure": iv["measure"],
                         "outcome": iv["outcome"], "lower_s": iv["lower_s"], "upper_s": iv["upper_s"],
                         "detection_s": iv.get("detection_s"), "verdict": iv["phases"]["verdict"]})
    write("recovery.csv", ["experiment_id", "scenario", "target_region", "measured_at", "measure", "outcome",
                           "lower_s", "upper_s", "detection_s", "verdict"], rows)
    write("markers.csv", ["label", "producer_region", "destination_region", "acknowledged", "missing_count",
                          "contiguous_prefix_last"],
          [{**r, "missing_count": len(r["missing"])} for r in metrics["rpo_checks"]])
    return out


def summarise(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    """Flat per-(experiment, target) rows, used by the CLI and the trials runner."""
    rows = []
    for e in metrics["experiments"]:
        for target, iv in e["intervals"].items():
            rows.append({"experiment_id": e["experiment_id"], "scenario": e["scenario"], "target": target,
                         "measure": iv["measure"], "outcome": iv["outcome"], "lower_s": iv["lower_s"],
                         "upper_s": iv["upper_s"], "verdict": iv["phases"]["verdict"],
                         "a0": utc_iso(e["activation"]["a0"])})
    return rows


# -- portable archives (T18B) ------------------------------------------------------------
def export_zip(bundle_dir: str | Path, zip_path: str | Path) -> Path:
    d = Path(bundle_dir)
    check = verify_bundle(d)
    if not check["ok"]:
        raise BundleError("refusing to export a bundle that fails verification: " + "; ".join(check["problems"]))
    listing = json.loads((d / "bundle.json").read_text(encoding="utf-8"))
    names = ["bundle.json", *sorted(listing["files"])]
    if (d / "bundle.sig").exists():
        names.append("bundle.sig")
    zp = Path(zip_path)
    zp.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name in names:
            info = zipfile.ZipInfo(f"{listing['run_id']}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, (d / name).read_bytes())
    return zp


def import_zip(zip_path: str | Path, dest_dir: str | Path, key: bytes | None = None) -> dict[str, Any]:
    """Extract an evidence archive after checking EVERY member first.

    Rejected before anything is written: absolute paths, drive letters, backslashes, '..',
    nested folders, symlinks, names outside the bundle vocabulary, more than one top-level
    folder, oversize members and archives over the total cap. Then the bundle is verified.
    """
    dest = Path(dest_dir)
    if dest.exists() and any(dest.iterdir()):
        raise BundleError(f"destination {dest} is not empty")
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise BundleError("not a zip archive") from None
    with z:
        members = z.infolist()
        if not members or len(members) > MAX_ZIP_FILES:
            raise BundleError("archive is empty or has too many members")
        roots, total = set(), 0
        for m in members:
            name = m.filename
            parts = name.split("/")
            if name.startswith(("/", "\\")) or ":" in name or "\\" in name or ".." in parts:
                raise BundleError(f"unsafe path in archive: {name!r}")
            leaf_ok = len(parts) == 2 and parts[0] and (_safe_name(parts[1]) or parts[1] in ("bundle.json", "bundle.sig"))
            if m.is_dir() or not leaf_ok or not _safe_name(parts[0]):
                raise BundleError(f"unexpected archive layout: {name!r}")
            if (m.external_attr >> 16) & 0o170000 == 0o120000:
                raise BundleError(f"symlink in archive: {name!r}")
            if m.file_size > MAX_FILE_BYTES:
                raise BundleError(f"{name} is larger than the {MAX_FILE_BYTES} byte cap")
            total += m.file_size
            roots.add(parts[0])
        if len(roots) != 1 or total > MAX_ZIP_TOTAL:
            raise BundleError("archive must hold exactly one bundle folder within the size cap")
        dest.mkdir(parents=True, exist_ok=True)
        for m in members:
            data = z.read(m)
            if len(data) != m.file_size:
                raise BundleError(f"{m.filename}: size differs from the archive header")
            (dest / m.filename.split("/")[1]).write_bytes(data)
    return {"bundle": str(dest), **verify_bundle(dest, key)}

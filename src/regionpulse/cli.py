"""Command line: regionpulse <command>. Standard library only (argparse)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
from .config import ManifestError, default_local_manifest, load_manifest

DEFAULT_LIVE_MANIFEST = "examples/local-fast.json"


def _manifest(path: str | None):
    return load_manifest(path) if path else default_local_manifest()


def cmd_config_validate(args) -> int:
    m = load_manifest(args.manifest)
    print(f"OK  profile={m.profile} regions={','.join(m.regions)} services={','.join(m.services)}")
    print(f"    probe every {m.probe_period_s}s, stale after {m.stale_after_s}s, max experiment {m.max_experiment_s}s")
    print(f"    manifest digest {m.digest}")
    if m.profile == "aws-lab":
        print("    aws-lab manifest is valid. This beta has no AWS deploy path: nothing was contacted.")
    return 0


def _key(path: str | None) -> bytes | None:
    if not path:
        return None
    key = Path(path).read_bytes().strip()
    if len(key) < 16:
        raise SystemExit("signing key must be at least 16 bytes")
    return key


def cmd_demo(args) -> int:
    from .lab import run_demo
    from .report import write_report

    manifest = _manifest(args.manifest)
    out = Path(args.out)
    key = _key(args.sign_key_file)
    print("RegionPulse simulated lab (two regions, in-process, simulated clock, synthetic data only)")
    print(f"store backend: {args.store}\n")
    result = run_demo(manifest, out, sign_key=key, store_backend=args.store)
    report, info = write_report(result["bundle"], key=key)
    m = info["metrics"]
    print("\n== Observer availability (S/(S+F), lower bound S/N, fresh-data ratio) ==")
    for t, v in m["targets"].items():
        print(f"  {t:<16} N={v['N']:<4} S={v['S']:<4} F={v['F']:<3} U={v['U']:<3} "
              f"observed={_pct(v['observed'])}  lower={_pct(v['lower_bound'])}  fresh={_pct(v['data_fresh_ratio'])}")
    print("\n== Recovery intervals ==")
    for e in m["experiments"]:
        for target, iv in e["intervals"].items():
            print(f"  {e['experiment_id']} {e['scenario']:<17} at {target:<16} ({iv['measure']:<9}) {_iv(iv)}")
    print("\n== Replication markers (RPO evidence) ==")
    for r in m["rpo_checks"]:
        print(f"  {r['label']:<26} {r['producer_region']}->{r['destination_region']}: "
              f"{r['acknowledged']} acknowledged, missing {len(r['missing'])} "
              f"({', '.join(r['missing'][:4]) + (' ...' if len(r['missing']) > 4 else '') or 'none'})")
    print("\n== Qualification gates ==")
    for g in info["gates"]:
        print(f"  {g['gate']} {g['status']:<12} {g['what']}")
    print(f"\nEvidence bundle: {result['bundle']}  ({'integrity OK' if info['check']['ok'] else 'PROBLEMS'}, "
          f"signature {info['check']['signature']})")
    print(f"Report:          {report}")
    return 0 if info["check"]["ok"] else 1


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:5.1f}%"


def _iv(iv: dict) -> str:
    if iv["outcome"] == "recovered":
        return f"recovered in ({iv['lower_s']:.0f}s, {iv['upper_s']:.0f}s]"
    return iv["outcome"].replace("_", " ")


def cmd_local_up(args) -> int:
    from .live import LiveStack

    m = load_manifest(args.manifest)
    stack = LiveStack(m, args.data_dir, seed_days=args.seed_days, bind=args.bind)
    p = m.local_ports
    if args.seed_days:
        print(f"seeded {sum(stack.seeded.values())} rows of synthetic history ({args.seed_days:g} days per region)")
    print("RegionPulse local stack (loopback only, synthetic data)")
    print(f"  status page + shared API : http://127.0.0.1:{p['router']}/?refresh=3")
    for r in m.regions:
        print(f"  {r} API{' ' * (17 - len(r))}: http://127.0.0.1:{p[r]}/v1/status")
    print(f"  operator console         : http://127.0.0.1:{p['admin']}/console "
          f"(token in {Path(args.data_dir) / 'operator.token'})")
    print("Press Ctrl+C to stop.")
    try:
        stack.run(until=(time.time() + args.for_seconds) if args.for_seconds else None)
    except KeyboardInterrupt:
        pass
    finally:
        stack.stop()
    return 0


def _admin(args, method: str, path: str, payload=None):
    from .transport import HttpEndpoint, Request

    m = load_manifest(args.manifest)
    token = (Path(args.data_dir) / "operator.token").read_text(encoding="utf-8").strip()
    ep = HttpEndpoint("admin", "127.0.0.1", m.local_ports["admin"])
    body = json.dumps(payload).encode() if payload is not None else b""
    resp = ep.request(Request(method, path, headers={"x-regionpulse-operator": token,
                                                     "content-type": "application/json"}, body=body), timeout=5)
    return resp.status, resp.json()


def _print_admin(status: int, body) -> int:
    print(json.dumps(body, indent=2))
    return 0 if status < 400 else 1


def cmd_ops(args) -> int:
    if args.action == "overview":
        return _print_admin(*_admin(args, "GET", "/operator/v1/overview"))
    if args.action == "alerts":
        return _print_admin(*_admin(args, "GET", "/operator/v1/alerts"))
    if args.action == "restore":
        return _print_admin(*_admin(args, "POST", "/operator/v1/restore/rehearse", {"region": args.region}))
    from .transport import HttpEndpoint, Request

    m = load_manifest(args.manifest)
    token = (Path(args.data_dir) / "operator.token").read_text(encoding="utf-8").strip()
    resp = HttpEndpoint("admin", "127.0.0.1", m.local_ports["admin"]).request(
        Request("GET", "/operator/v1/metrics", headers={"x-regionpulse-operator": token}), timeout=5)
    print(resp.body.decode("utf-8"), end="")
    return 0 if resp.status == 200 else 1


def cmd_bundle(args) -> int:
    from .evidence import BundleError, export_zip, import_zip, verify_bundle

    key = _key(getattr(args, "key_file", None))
    try:
        if args.action == "verify":
            res = verify_bundle(args.bundle, key)
        elif args.action == "export":
            res = {"ok": True, "zip": str(export_zip(args.bundle, args.zip))}
        else:
            res = import_zip(args.zip, args.dest, key)
    except BundleError as exc:
        print(f"bundle rejected: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_trials(args) -> int:
    from .trials import run_trials

    res = run_trials(_manifest(args.manifest), args.out, count=args.count, seed=args.seed)
    print("\n== Summary (recovery upper bound, seconds) ==")
    for key, v in res["summary"].items():
        print(f"  {key:<34} n={v['n']:<3} median={v['upper_s_median']}  max={v['upper_s_max']}  outcomes={v['outcomes']}")
    print(f"\nWrote {Path(args.out) / 'trials.json'} and trials.svg")
    return 0


def cmd_bench(args) -> int:
    from .bench import run_bench

    rates = tuple(int(x) for x in args.rates.split(","))
    run_bench(_manifest(args.manifest), args.out, days=args.days, rates=rates, seconds=args.seconds)
    print(f"Wrote {Path(args.out) / 'bench.json'} and bench.svg")
    return 0


def cmd_iac(args) -> int:
    from .iac import check_dir

    res = check_dir(args.dir)
    for r in res["rules"]:
        print(f"  {r['rule']} {r['result']:<4} {r['what']}")
    for f in res["findings"]:
        print(f"  FAIL {f['rule']} {f['where']}: {f['message']}")
    print(f"{len(res['files'])} files, {res['blocks']} blocks: {'OK' if res['ok'] else 'POLICY VIOLATIONS'}")
    return 0 if res["ok"] else 1


def cmd_aws(args) -> int:
    from .aws import plan

    m = load_manifest(args.manifest)
    if args.action == "preflight":
        res = plan.preflight(m)
        for c in res["checks"]:
            print(f"  {c['result']:<8} {c['check']}: {c['detail']}")
        print("ready to plan" if res["ok"] else "not ready (offline preflight cannot confirm the account)")
        return 0 if res["ok"] else 1
    if args.action == "tfvars":
        text = json.dumps(plan.tfvars(m), indent=2) + "\n"
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text, end="")
        return 0
    prices = plan.load_prices(args.prices) if args.prices else {}
    res = plan.estimate(m, prices, days=args.days)
    for line in res["lines"]:
        cost = "price not supplied" if line["cost_usd"] is None else f"${line['cost_usd']:.4f}"
        print(f"  {line['item']:<30} {line['quantity']:>14,.0f}  {cost}")
    total = "unknown (missing prices)" if res["total_usd"] is None else f"${res['total_usd']:.2f}"
    print(f"  total for {args.days:g} days: {total}; budget cap ${res['budget_usd_max']}")
    return 0


def cmd_experiment(args) -> int:
    if args.action == "run":
        return _print_admin(*_admin(args, "POST", "/operator/v1/experiments", {
            "scenario": args.scenario, "target_region": args.region, "duration_s": args.duration,
            "approver": args.approver}))
    if args.action == "stop":
        return _print_admin(*_admin(args, "POST", f"/operator/v1/experiments/{args.id}/stop"))
    if args.action == "clear":
        return _print_admin(*_admin(args, "POST", "/operator/v1/faults/clear"))
    return _print_admin(*_admin(args, "GET", "/operator/v1/experiments"))


def cmd_incident(args) -> int:
    payload = {"incident_id": args.incident, "event_id": args.event, "kind": args.kind, "message": args.message,
               "owner_region": args.region, "actor": args.actor, "approval_ref": args.approval_ref}
    if args.previous:
        payload["previous_event_id"] = args.previous
    return _print_admin(*_admin(args, "POST", f"/regions/{args.region}/operator/v1/incidents", payload))


def cmd_synthetic(args) -> int:
    return _print_admin(*_admin(args, "POST", "/operator/v1/synthetic",
                                {"region": args.region, "service": args.service, "mode": args.mode}))


def cmd_observe(args) -> int:
    from .clock import SystemClock
    from .lab import BrowserModel, export_run
    from .observer import Journal, Observer
    from .report import write_report
    from .transport import HttpEndpoint

    m = load_manifest(args.manifest)
    clock = SystemClock()
    out = Path(args.out)
    work = out / "_work"
    work.mkdir(parents=True, exist_ok=True)
    journal_path = work / "journal.ndjson"
    if journal_path.exists():
        journal_path.unlink()
    targets = {f"direct:{r}": HttpEndpoint(f"direct:{r}", "127.0.0.1", m.local_ports[r]) for r in m.regions}
    targets["shared"] = HttpEndpoint("shared", "127.0.0.1", m.local_ports["router"])
    journal = Journal(journal_path, fsync=True)
    obs = Observer(m, targets, clock, journal)
    obs.start(m.profile)
    browser = BrowserModel()
    snapshots = []
    started = clock.now()
    print(f"Observing {', '.join(sorted(targets))} every {m.observer_period_s}s for {args.duration}s (run {obs.run_id})")
    next_t = started
    try:
        while clock.now() < started + args.duration:
            res = obs.sample()
            r = res["shared"]
            ok = r["outcome"] == "success"
            view = browser.apply(clock.now(), ok, {"served_region": r["served_region"], "aggregate": r["aggregate"]}
                                 if ok else None, None if ok else r["error"])
            snapshots.append({"t": clock.now(), "at": r["at"], **view})
            line = "  ".join(f"{t}={x['outcome'][:4]}/{x['aggregate'] or x['error']}" for t, x in sorted(res.items()))
            print(f"  {r['at']}  {line}")
            next_t += m.observer_period_s
            time.sleep(max(0.0, next_t - clock.now()))
    except KeyboardInterrupt:
        print("stopped early; the run is marked as it is")
    obs.finish()
    journal.close()
    try:
        _, experiments = _admin(args, "GET", "/operator/v1/experiments")
        _, markers = _admin(args, "GET", "/operator/v1/markers")
    except Exception as exc:  # the observer must still produce evidence if the stack is gone
        print(f"could not read lab records from the admin API ({exc.__class__.__name__}); exporting without them")
        experiments, markers = [], {"acks": {}, "checks": []}
    bundle, _ = export_run(out / "bundle", m, obs.run_id, "live loopback servers, real clock", started, clock.now(),
                           journal_path, experiments, markers, snapshots)
    report, info = write_report(bundle)
    print(f"Evidence bundle: {bundle}\nReport: {report}")
    return 0


def cmd_report(args) -> int:
    from .evidence import BundleError
    from .report import write_report

    try:
        path, info = write_report(args.bundle, args.out, key=_key(args.key_file))
    except BundleError as exc:
        print(f"bundle rejected: {exc}", file=sys.stderr)
        return 2
    check = info["check"]
    print(f"bundle integrity: {'OK' if check['ok'] else 'PROBLEMS: ' + '; '.join(check['problems'])}")
    print(f"recomputed metrics match metrics.json: {info['metrics_match']}")
    print(f"report written to {path}")
    return 0 if check["ok"] and info["metrics_match"] is not False else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="regionpulse", description="Two-region status page and resilience lab (local beta).")
    p.add_argument("--version", action="version", version=f"regionpulse {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    cfg = sub.add_parser("config", help="manifest tools")
    cfg_sub = cfg.add_subparsers(dest="action", required=True)
    v = cfg_sub.add_parser("validate", help="validate a manifest")
    v.add_argument("--manifest", required=True)
    v.set_defaults(fn=cmd_config_validate)

    d = sub.add_parser("demo", help="run the simulated two-region scenario and write an evidence report")
    d.add_argument("--out", default="demo-output")
    d.add_argument("--manifest", help="defaults to the plan's values (60s probes, 5s observer)")
    d.add_argument("--store", choices=["sqlite", "dynamodb-fake"], default="sqlite",
                   help="dynamodb-fake runs the DynamoDB adapter on an in-memory fake client")
    d.add_argument("--sign-key-file", help="HMAC key file; adds bundle.sig (keyed integrity, not provenance)")
    d.set_defaults(fn=cmd_demo)

    tr = sub.add_parser("trials", help="many seeded simulated failover trials and their distribution")
    tr.add_argument("--count", type=int, default=12)
    tr.add_argument("--seed", type=int, default=2026)
    tr.add_argument("--out", default="trials-output")
    tr.add_argument("--manifest")
    tr.set_defaults(fn=cmd_trials)

    be = sub.add_parser("bench", help="read-path latency on a seeded history fixture over loopback HTTP")
    be.add_argument("--days", type=float, default=30)
    be.add_argument("--rates", default="10,25,50")
    be.add_argument("--seconds", type=float, default=5)
    be.add_argument("--out", default="bench-output")
    be.add_argument("--manifest")
    be.set_defaults(fn=cmd_bench)

    bu = sub.add_parser("bundle", help="evidence bundle tools")
    bu_sub = bu.add_subparsers(dest="action", required=True)
    bv = bu_sub.add_parser("verify")
    bv.add_argument("--bundle", required=True)
    bv.add_argument("--key-file")
    bx = bu_sub.add_parser("export", help="portable zip of a verified bundle")
    bx.add_argument("--bundle", required=True)
    bx.add_argument("--zip", required=True)
    bi = bu_sub.add_parser("import", help="check every member, extract, verify")
    bi.add_argument("--zip", required=True)
    bi.add_argument("--dest", required=True)
    bi.add_argument("--key-file")
    for sp in (bv, bx, bi):
        sp.set_defaults(fn=cmd_bundle)

    iac = sub.add_parser("iac", help="infrastructure-as-code tools (never applies anything)")
    iac_sub = iac.add_subparsers(dest="action", required=True)
    ic = iac_sub.add_parser("check", help="static policy checks on infra/*.tf")
    ic.add_argument("--dir", default="infra")
    ic.set_defaults(fn=cmd_iac)

    aws = sub.add_parser("aws", help="offline AWS planning (no AWS calls)")
    aws_sub = aws.add_subparsers(dest="action", required=True)
    for name, helptext in (("preflight", "offline readiness checks"), ("tfvars", "Terraform variables from a manifest"),
                           ("estimate", "usage quantities and cost from operator-supplied prices")):
        sp = aws_sub.add_parser(name, help=helptext)
        sp.add_argument("--manifest", default="examples/aws-lab.example.json")
        sp.set_defaults(fn=cmd_aws)
        if name == "tfvars":
            sp.add_argument("--out")
        if name == "estimate":
            sp.add_argument("--prices", help="JSON price file; see examples/aws-prices.example.json")
            sp.add_argument("--days", type=float, default=30)

    def live_opts(sp):
        sp.add_argument("--manifest", default=DEFAULT_LIVE_MANIFEST)
        sp.add_argument("--data-dir", default=".regionpulse")

    loc = sub.add_parser("local", help="run the lab on loopback servers")
    loc_sub = loc.add_subparsers(dest="action", required=True)
    up = loc_sub.add_parser("up", help="start both regions, the router and the status page")
    live_opts(up)
    up.add_argument("--for-seconds", type=int, default=0, help="stop by itself after this many seconds")
    up.add_argument("--seed-days", type=float, default=0, help="pre-load this many days of synthetic history")
    up.add_argument("--bind", default="127.0.0.1", help="listen address (a container uses 0.0.0.0)")
    up.set_defaults(fn=cmd_local_up)

    ob = sub.add_parser("observe", help="independent observer against a running local stack")
    live_opts(ob)
    ob.add_argument("--duration", type=int, default=60)
    ob.add_argument("--out", default="observe-output")
    ob.set_defaults(fn=cmd_observe)

    ex = sub.add_parser("experiment", help="bounded lab experiments on a running local stack")
    ex_sub = ex.add_subparsers(dest="action", required=True)
    run = ex_sub.add_parser("run")
    live_opts(run)
    run.add_argument("--scenario", choices=["single-api", "replication-pause", "writer-halt"], required=True)
    run.add_argument("--region", required=True)
    run.add_argument("--duration", type=int, required=True, help="seconds; capped by max_experiment_s")
    run.add_argument("--approver", default="operator-1")
    stop = ex_sub.add_parser("stop")
    live_opts(stop)
    stop.add_argument("--id", required=True)
    clr = ex_sub.add_parser("clear", help="independent stop: delete every fault flag directly")
    live_opts(clr)
    ls = ex_sub.add_parser("list")
    live_opts(ls)
    for sp in (run, stop, clr, ls):
        sp.set_defaults(fn=cmd_experiment)

    inc = sub.add_parser("incident", help="publish an incident notice (append-only)")
    inc_sub = inc.add_subparsers(dest="action", required=True)
    pub = inc_sub.add_parser("publish")
    live_opts(pub)
    pub.add_argument("--region", required=True)
    pub.add_argument("--incident", required=True, help="e.g. INC-2026-001")
    pub.add_argument("--event", required=True, help="unique event id, e.g. evt-0001")
    pub.add_argument("--kind", choices=["open", "update", "resolved"], required=True)
    pub.add_argument("--message", required=True)
    pub.add_argument("--previous", help="previous event id (update/resolved)")
    pub.add_argument("--actor", default="operator-1")
    pub.add_argument("--approval-ref", default="local-demo")
    pub.set_defaults(fn=cmd_incident)

    syn = sub.add_parser("synthetic", help="set a synthetic service's behaviour (lab knob)")
    syn_sub = syn.add_subparsers(dest="action", required=True)
    st = syn_sub.add_parser("set")
    live_opts(st)
    st.add_argument("--region", required=True)
    st.add_argument("--service", required=True)
    st.add_argument("--mode", required=True)
    st.set_defaults(fn=cmd_synthetic)

    ops = sub.add_parser("ops", help="operator views of a running local stack")
    ops_sub = ops.add_subparsers(dest="action", required=True)
    for name in ("overview", "alerts", "metrics", "restore"):
        sp = ops_sub.add_parser(name)
        live_opts(sp)
        if name == "restore":
            sp.add_argument("--region", required=True)
        sp.set_defaults(fn=cmd_ops)

    rep = sub.add_parser("report", help="verify a bundle, recompute metrics and write report.html")
    rep.add_argument("--bundle", required=True)
    rep.add_argument("--out")
    rep.add_argument("--key-file")
    rep.set_defaults(fn=cmd_report)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except ManifestError as exc:
        print("manifest invalid:", file=sys.stderr)
        for path, msg in exc.errors:
            print(f"  {path}: {msg}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"not found: {exc.filename}", file=sys.stderr)
        return 2

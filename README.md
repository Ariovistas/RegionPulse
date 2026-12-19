# RegionPulse

[![ci](https://github.com/Ariovistas/RegionPulse/actions/workflows/ci.yml/badge.svg)](https://github.com/Ariovistas/RegionPulse/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![No runtime dependencies](https://img.shields.io/badge/runtime%20deps-none-success)
![Terraform](https://img.shields.io/badge/IaC-Terraform%20(not%20applied)-7B42BC?logo=terraform&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

**A two-region status page that tells the truth during failures, and a resilience lab that breaks one region on purpose and measures how fast things recover.**

RegionPulse runs the same status service in two regions. Each region probes a set of services, writes what it saw to its own append-only store, and replicates to the other region. A shared hostname routes visitors to a healthy region. When something breaks, the page says STALE or UNKNOWN instead of pretending everything is fine, and the lab reports recovery as an interval backed by evidence, not as one flattering number.

Everything runs on one machine with no cloud account. Python standard library only. The AWS design from the design plan is included as Terraform and an offline planner, but **nothing in this repository calls AWS or applies infrastructure**.

![Public status page with a week of seeded history and an open incident](docs/screenshots/status-page.png)

## Try it in one command

```bash
docker compose up --build lab
```

Then open:

- <http://127.0.0.1:8740/> for the public status page (7 days of seeded history)
- <http://127.0.0.1:8749/console> for the operator console. Get the token with `docker compose exec lab cat /data/operator.token`.

Or without Docker:

```bash
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
./scripts/demo.sh                                       # simulated failover, signed evidence, trials, IaC checks
```

## Features

**Status page and API**
- Public status page with per-region uptime bars, a service detail view and incident notices. Plain JS, strict Content-Security-Policy, no inline script.
- Read-only public API: `/v1/status`, `/v1/services/{id}/history` with opaque, region-bound cursors, `/v1/incidents`, and an [OpenAPI description](src/regionpulse/openapi.json).
- Stale data is labelled with its age. Missing evidence is UNKNOWN, never "operational".

**Two regions, done honestly**
- One store per region (SQLite, or a DynamoDB-shaped adapter on a fake client), append-only, with ownership rules: a region can only write its own records.
- Async, pausable replication with hash checks. A conflicting payload is set aside and counted, never overwritten.
- Health-aware router that behaves like DNS with health checks: failover only after N failed checks, and clients keep their cached answer until its TTL runs out.

**Resilience lab**
- Three bounded experiments: `single-api` (a region's API fails), `replication-pause`, and `writer-halt` (a region stops probing).
- Draft, approve (bound to a digest of the exact scope), start. One at a time, duration capped at 300 s, and every fault flag expires on its own, so a crashed controller can't leave a region broken.
- An independent observer writes an append-only journal. Recovery is measured as `(lower, upper]` from that journal, with explicit outcomes such as "no observed outage" or "censored".
- Replication markers give recovery-point (RPO) evidence: which acknowledged writes were not yet visible at recovery, and whether they arrived later.
- Restore rehearsal: back up a region, restore into a new store and compare every expected event. Live readers are never switched.

**Operations**
- Operator console on a separate loopback listener: routing, alerts, replication, region health, experiments, restore rehearsal and a live log.
- Eight alert rules with pending and firing states, each linked to a section of the [runbook](docs/operations.md).
- Prometheus metrics with a closed label vocabulary and a series cap, and structured logs with secret redaction.

**Evidence you can check**
- Every run writes an evidence bundle: observer journal, experiments, markers, alerts, restore results, CSV exports and a SHA-256 listing. An optional HMAC signature (`bundle.sig`) shows the bundle was not edited after signing.
- `regionpulse report` recomputes every metric from the raw journal and refuses tampered bundles. Zip import rejects path traversal, symlinks and extra roots before extracting anything.
- Twelve qualification gates (G01-G12) report pass, fail, "local only" or "not run". The AWS gates say "not run" because this is a local run.

**AWS, planned but not applied**
- Terraform for two regions: a DynamoDB global table, Lambda and an HTTP API per region, EventBridge Scheduler, a Route 53 health check and record, CloudFront with two S3 origins, a budget and a CloudWatch alarm.
- `regionpulse iac check` runs eight static policy rules (no public buckets, no wildcard writes, approved regions only, budget present, no credentials in the config, and more).
- `regionpulse aws preflight | tfvars | estimate` work offline. The estimate counts requests and prints "unknown" until you supply prices.

## Screenshots

| Service detail | Operator console |
|---|---|
| ![Per-region history for checkout-api, with a failure window and a restart gap](docs/screenshots/service-detail.png) | ![Operator console during a replication-pause experiment](docs/screenshots/operator-console.png) |

The evidence report from `regionpulse demo` (full page): [docs/screenshots/evidence-report.png](docs/screenshots/evidence-report.png).

All four were taken from the Docker image with headless Chromium (`scripts/screenshots.py`), with no browser console errors.

## Architecture

```mermaid
flowchart TB
    browser["Browser / independent observer"]
    router["Shared hostname (router)<br/>health checks, failure threshold, cached answer + TTL<br/>serves the static status page"]
    subgraph A["region-a"]
        apiA["Regional API<br/>/live /ready /v1/status<br/>/v1/services/{id}/history /v1/incidents"]
        storeA[("region-a store<br/>append-only")]
        writerA["Writer<br/>probes every slot<br/>observation + heartbeat"]
        synA["Synthetic services"]
    end
    subgraph B["region-b"]
        apiB["Regional API"]
        storeB[("region-b store<br/>append-only")]
        writerB["Writer"]
        synB["Synthetic services"]
    end
    admin["Admin API + operator console<br/>loopback only, token, origin guard"]
    lab["Experiment controller<br/>self-expiring fault flags"]
    evidence["Evidence bundle<br/>journal, markers, alerts, restore, CSV<br/>SHA-256 listing + optional HMAC"]

    browser --> router
    router --> apiA
    router --> apiB
    apiA --> storeA
    apiB --> storeB
    writerA --> synA
    writerB --> synB
    writerA --> storeA
    writerB --> storeB
    storeA <-- "async replication<br/>(pausable, hash-checked)" --> storeB
    admin --> lab
    lab -. "fault flags" .-> apiA
    lab -. "fault flags" .-> storeB
    browser -. "journal" .-> evidence
```

More detail, including how each local piece maps to AWS, is in [docs/architecture.md](docs/architecture.md). Design decisions are recorded as [ADRs](docs/adr/).

## Demo walkthrough

`regionpulse demo` runs a scripted 25-minute scenario on a simulated clock and finishes in a few seconds. Abridged output:

```
[2026-12-17T10:05:00Z + 300s] EXP-001 single-api on region-a for 120s, expires on its own at 2026-12-17T10:07:00Z
[2026-12-17T10:05:00Z + 300s] browser on shared hostname: STALE - showing snapshot from region-a 30s old, marked stale (http_503)
[2026-12-17T10:05:30Z + 330s] browser on shared hostname: OPERATIONAL - served by region-b
[2026-12-17T10:07:00Z + 420s] region-a API fault expired on its own (no controller action needed)
[2026-12-17T10:14:00Z + 840s] marker check (at recovery): region-a -> region-b: 14 acknowledged, 4 not yet visible
[2026-12-17T10:15:00Z + 900s] marker check (after 60s reconciliation): region-a -> region-b: 15 acknowledged, 0 not yet visible
[2026-12-17T10:23:00Z +1380s] region-b writer scheduler restarts on its own; its heartbeat resumes
[2026-12-17T10:25:30Z +1530s] restore rehearsal for region-a: PASSED - 146 expected events, 0 missing, 0 mismatched

== Recovery intervals ==
  EXP-001 single-api        at direct:region-a  (http     ) recovered in (115s, 120s]
  EXP-001 single-api        at shared           (http     ) recovered in (25s, 30s]
  EXP-002 replication-pause at direct:region-b  (freshness) recovered in (235s, 240s]
  EXP-002 replication-pause at shared           (freshness) no observed outage
  EXP-003 writer-halt       at direct:region-b  (freshness) recovered in (235s, 240s]

== Qualification gates ==
  G01-G09 pass
  G10 local only   IAM / IaC policy check (local static check only)
  G11 not run      AWS Route 53 failover observed
  G12 not run      DynamoDB global table replication observed
```

What that shows:

1. **Region-a's API fails for 120 s.** Visitors keep their last snapshot, marked STALE with its age. Within 30 s the shared hostname serves region-b.
2. **The fault removes itself.** No controller action is needed.
3. **Replication pauses for 240 s.** Region-b's view of region-a goes from fresh to UNKNOWN. Four acknowledged writes are not yet visible at recovery, and all of them are there a minute later.
4. **A writer stops.** The page shows the missing data as UNKNOWN instead of claiming the service is down.
5. **A restore rehearsal** restores region-a into a new store and finds every expected event.

`scripts/demo.sh` adds a signing key, verifies the bundle, runs 50 seeded trials and the offline infrastructure checks.

## Charts

**Seeded failover trials** (`regionpulse trials --count 200 --seed 7`). Each grey bar is one fault window, and the coloured box is the recovery interval seen on the shared hostname. The chart shows the first 30 trials.

![Recovery intervals across seeded trials](docs/charts/trials.svg)

Summary of all 200 trials:

| Scenario | Measured at | Samples | Median upper bound | Outcomes |
|---|---|---|---|---|
| single-api | shared hostname | 131 | 28 s | 67 recovered, 64 no observed outage |
| single-api | the faulted region | 131 | 144 s | 131 recovered |
| replication-pause | the other region | 34 | 187 s | 26 recovered, 8 no observed outage |
| writer-halt | shared hostname | 35 | 242.5 s | 20 recovered, 15 no observed outage |

The shared hostname recovers in about 30 s because the router fails over after its threshold, while the faulted region itself is only back when the fault expires. That gap is why you run two regions.

**Read latency** on 30 days of seeded history (259,200 rows), over loopback HTTP with SQLite. This is a laptop measurement, not an AWS one. See [docs/benchmarks.md](docs/benchmarks.md).

![p50, p95 and p99 read latency at 10, 25 and 50 requests per second](docs/charts/bench.svg)

## Quick start

Needs Python 3.11 or newer. There are no runtime dependencies.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"        # dev adds pytest and ruff; ".[aws]" adds boto3 for the optional AWS adapter
```

### Run it live

```bash
regionpulse local up --seed-days 7       # terminal 1; Ctrl+C to stop
```

This starts two regional APIs, two sets of synthetic services, the router and the admin API on `127.0.0.1`, using `examples/local-fast.json` (short timings). Open <http://127.0.0.1:8740/> for the status page and the console URL that `local up` prints. In a second terminal:

```bash
regionpulse observe --duration 120 --out observe-output &
regionpulse experiment run --scenario single-api --region region-a --duration 30
regionpulse incident publish --region region-a --incident INC-2026-001 --event evt-0001 \
    --kind open --message "Investigating elevated errors in region-a"
regionpulse ops overview
regionpulse experiment clear             # independent stop: removes every fault flag at once
```

Ports: router 8740, region-a 8741, region-b 8742, synthetic services 8743/8744, admin 8749. The admin API needs the token that `local up` writes to `.regionpulse/operator.token` (file mode 0600). The CLI reads it for you.

### Docker

```bash
docker compose up --build lab
docker compose --profile demo run --rm --user "$(id -u):$(id -g)" demo    # bundle lands in ./demo-output
```

The container runs as a non-root user with a read-only root filesystem and no Linux capabilities, and ports are published on `127.0.0.1` only. The admin API checks the `Host` header against its own port, so publish it on the same port number (8749:8749), or the console answers 403.

### Make targets

`make install`, `make lint`, `make test`, `make test-js`, `make demo`, `make trials`, `make bench`, `make iac`, `make up`, `make docker-up`.

## CLI reference

| Command | What it does |
|---|---|
| `regionpulse demo [--store sqlite\|dynamodb-fake] [--sign-key-file F]` | Simulated two-region scenario, evidence bundle and report |
| `regionpulse local up [--seed-days N] [--bind ADDR]` | Live lab on loopback HTTP |
| `regionpulse observe --duration S --out DIR` | Independent observer against a running lab |
| `regionpulse experiment run\|stop\|clear\|list` | Bounded lab experiments |
| `regionpulse incident publish ...` | Append an incident event (open, update, resolved) |
| `regionpulse synthetic set --region R --service S --mode M` | Make a synthetic service fail on purpose |
| `regionpulse ops overview\|alerts\|metrics\|restore` | Operator views of a running lab |
| `regionpulse report --bundle DIR [--key-file F]` | Verify a bundle, recompute metrics, write report.html |
| `regionpulse bundle verify\|export\|import` | Integrity, signatures and safe zip transfer |
| `regionpulse trials --count N --seed S` | Many seeded failover trials and their distribution |
| `regionpulse bench --days D --rates 10,25,50` | Read latency on a seeded history fixture |
| `regionpulse iac check --dir infra` | Static policy checks on the Terraform (never applies) |
| `regionpulse aws preflight\|tfvars\|estimate` | Offline AWS planning (no AWS calls) |
| `regionpulse config validate --manifest F` | Validate a manifest and print its digest |

## Testing

```bash
pytest -q                     # 372 tests
node --test tests/web/*.test.js        # browser models (pytest runs these too when node is installed)
ruff check .
```

The suite follows the plan's acceptance tests (T01A-T18C). [docs/traceability.md](docs/traceability.md) maps each one to the tests that cover it, and says plainly which ones need a real AWS account. The store contract tests run against both the SQLite store and the DynamoDB adapter. Live tests start the whole stack on free loopback ports.

CI (`.github/workflows/ci.yml`) runs lint, the test matrix on Python 3.11 to 3.13, the signed demo, trials, `terraform fmt` and `validate`, and a Docker build with a healthcheck smoke test.

## What is real and what is simulated

| Area | Design plan | This repository |
|---|---|---|
| Regions | Two AWS regions | Two local processes, or an in-process simulation with a simulated clock |
| Regional API | API Gateway + Lambda | Python handlers on loopback HTTP, plus a tested Lambda adapter |
| Data | DynamoDB global table | SQLite per region and an async replicator; a DynamoDB adapter tested on a fake client |
| Routing | Route 53 health checks | In-process router with threshold and TTL; Route 53 in Terraform |
| Static site | CloudFront with two S3 origins | Router serves the page; CloudFront and S3 in Terraform |
| Fault injection | AWS FIS with stop conditions | Self-expiring fault flags with digest-bound approval |
| Infrastructure | Terraform with a budget guard | Terraform included and statically checked, never applied |
| Evidence | Signed bundles | SHA-256 listing plus optional HMAC (shows integrity, not who produced it) |
| Services | Real services | Synthetic services with switchable failure modes |

## Project layout

```
src/regionpulse/       core: config, store, replicator, projection, probe, api, router, experiment,
                       observer, metrics, monitoring, evidence, report, backup, trials, bench, live, cli
src/regionpulse/aws/   DynamoDB store, fake client, offline planner, Lambda handlers
src/regionpulse/web/   status page and operator console (plain JS)
infra/                 Terraform for the AWS design (not applied)
examples/              manifests, and a price template with no prices filled in
docs/                  architecture, ADRs, operations runbook, API, benchmarks, traceability, AWS notes
scripts/               demo.sh, screenshots.py
tests/                 pytest suite and tests/web (Node)
```

## Data

All data is synthetic. Services, incidents and markers are generated by the lab. The account id in the examples is a placeholder, and no keys or credentials are stored in the repository.

## Security

See [SECURITY.md](SECURITY.md) for the threat model and how to report a problem.

## License

MIT. See [LICENSE](LICENSE).

---

Part of [my software portfolio](https://ariovistas.github.io): projects across AI, security, cloud, DevOps, backend and web.

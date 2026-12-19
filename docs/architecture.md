# Architecture

RegionPulse follows the design plan (capabilities RP-C001 to RP-C018). This page explains how the
pieces fit, what each one promises, and how the local lab maps to the AWS design.

## Data flow

```mermaid
sequenceDiagram
    participant S as Scheduler (slot timer)
    participant W as Writer (region-a)
    participant X as Synthetic service
    participant A as region-a store
    participant R as Replicator
    participant B as region-b store
    participant P as Projection / API
    S->>W: slot 10:05:00Z (may be delivered twice)
    W->>A: already have this slot? replay, do not probe again
    W->>X: GET /probe (deadline, no redirects, body cap)
    X-->>W: 200 {"contract": ..., "status": "ok"}
    W->>A: put observation + heartbeat marker (create-only)
    A->>R: rows after the last shipped sequence
    R->>B: apply replicated row (hash checked, owner checked)
    P->>A: newest slot per producer, stale after N seconds
    P-->>P: aggregate: UNKNOWN beats OPERATIONAL when evidence is missing
```

## Components

| Capability | Module | What it guarantees |
|---|---|---|
| RP-C001 configuration | `config.py` | Unknown fields, duplicate regions, missing or ambiguous durations and missing safety limits are rejected with a path. The manifest digest goes into every record and bundle. |
| RP-C002 probes | `probe.py` | Each probe has a deadline, refuses redirects, caps the body and checks a contract. Results are `ok`, `timeout`, `error` or `bad_body`, with a private diagnostic. Durations use a monotonic clock. |
| RP-C003 ingestion | `probe.py` (`RegionalWriter`) | One observation per service, region and slot. A second delivery of the same slot replays the stored result instead of probing again. |
| RP-C004 store | `store.py`, `aws/dynamo.py` | Append-only, create-only keys. A region writes only its own keys. A different payload for an existing key is a conflict: kept aside and counted, never applied. |
| RP-C005 replication | `replicator.py` | Ships rows in sequence order with their hash. It can be delayed or paused (lab only), and a pause flag expires on its own. Heartbeat markers make lag visible. |
| RP-C006 projection | `projection.py` | Newest valid slot per producer. Future-dated rows are ignored, rows older than `stale_after_s` become UNKNOWN, and the result does not depend on arrival order or duplicates. |
| RP-C007 readiness | `api.py` | `/live` says the process runs. `/ready` says the local store is readable and no lab fault is active. A slow remote region does not make a region unready; it shows as uncertainty in the status. |
| RP-C008 routing | `router.py` | A region is removed after `failure_threshold` failed checks and returns after consecutive passes. Clients keep the cached answer until its TTL runs out, so failover is measured, not instant. |
| RP-C009 public API | `api.py`, `openapi.json` | Allow-listed JSON fields, typed `application/problem+json` errors, `Cache-Control: no-store`, bounded `limit`, opaque cursors bound to the region. Probe diagnostics never leave the store. |
| RP-C010 status UI | `web/` | Static page with a strict CSP and no inline script. Keeps the last good snapshot and labels its age when both APIs fail. |
| RP-C011 incidents | `api.py` | Append-only event chains (`open`, `update`, `resolved`) owned by one region. Two updates on the same previous event: one wins, the other gets 409. |
| RP-C012 monitoring | `monitoring.py` | Counters and gauges with a closed label vocabulary and a series cap; structured logs with redaction; eight alert rules with pending and firing states. |
| RP-C013 observer | `observer.py` | Runs outside the system under test. Writes a `scheduled` line before each request, so a crash leaves an unknown sample, not a missing one. |
| RP-C014 recovery metrics | `metrics.py` | Recovery is `(lower, upper]` from fault activation to the first sustained success, with outcomes `recovered`, `no_observed_outage`, `censored` and `inconclusive`. Missing markers are gaps, never zero. |
| RP-C015 experiments | `experiment.py`, `lab.py` | Draft, approval bound to a digest of the scope, start before the approval expires. One at a time, duration capped, fault flag expires on its own, plus an independent `clear`. |
| RP-C016 backup and restore | `backup.py` | Backups go into a new file. Restores never overwrite a store. A rehearsal compares every expected event and leaves live readers alone. |
| RP-C017 infrastructure | `infra/`, `iac.py`, `aws/plan.py` | Terraform for the AWS design, a static policy check, and an offline preflight, tfvars and cost estimate. Never applied. |
| RP-C018 evidence | `evidence.py`, `report.py` | Bundle with a SHA-256 listing and optional HMAC. Metrics are recomputed from the raw journal. Zip import checks every member before extracting. |

## Keys

| Record | Partition key | Sort key | Owner |
|---|---|---|---|
| Observation | `OBS#<service>#<region>` | slot time (ISO 8601) | the producing region |
| Heartbeat marker | `HB#<region>` | slot time | the producing region |
| Incident event | `INC#<incident id>#<owner region>` | publish time `#` event id | the incident's owner region |

Lab fault flags live in a separate control table in each store. They are create-only, expire on their own and are never replicated.

The DynamoDB adapter stores the same keys as `pk` and `sk`. Only incident rows get the secondary index
attributes (see [ADR 0001](adr/0001-sparse-secondary-index.md)).

## Local lab and AWS

| Local piece | AWS piece in `infra/` |
|---|---|
| Two `RegionApp` servers on loopback | API Gateway HTTP API and a Lambda per region (`modules/regional_app`) |
| SQLite store per region, or `DynamoStore` on a fake client | DynamoDB global table with point-in-time recovery (`modules/table`) |
| `Replicator` | DynamoDB global table replication |
| Writer loop | EventBridge Scheduler invoking the writer Lambda |
| `HealthRouter` | Route 53 health check on `/ready` and a record (`modules/routing`) |
| Router serving `web/` | CloudFront with two S3 origins and a response headers policy (`modules/static_site`) |
| Fault flags | AWS FIS in the plan (not in this Terraform) |
| `monitoring.py` alerts | CloudWatch alarm and a budget (`modules/observability`) |

[ADR 0002](adr/0002-simulated-regions.md) explains why the regions are simulated, and
[aws-deployment.md](aws-deployment.md) lists what a real deployment would still need.

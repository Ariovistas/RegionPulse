# Operations runbook

This runbook covers the local lab (`regionpulse local up`) and the same checks you would run
against an AWS deployment. Every alert rule in `src/regionpulse/monitoring.py` links to one
section below. Alerts are evaluated on the admin listener and shown in the operator console.

Useful commands while the lab runs (the token is in `<data-dir>/operator.token`):

```bash
regionpulse ops overview --data-dir .regionpulse   # regions, routing, replication, alerts
regionpulse ops alerts   --data-dir .regionpulse   # only the alert table
regionpulse ops metrics  --data-dir .regionpulse   # Prometheus text format
regionpulse experiment clear --data-dir .regionpulse  # clear every lab fault at once
```

Fault flags always expire on their own. If anything below says "clear the fault", the expiry
will also clear it, at the latest when the approved duration ends.

<a id="writer-heartbeat-missing"></a>
## WriterHeartbeatMissing (warning)

**What it means.** A region's writer has not written a heartbeat marker for more than two probe
intervals. The status page for that region stops gaining new slots, so its history will show a gap.

**Check.**
1. `regionpulse ops overview` and look at `regions[].heartbeat_age_s`.
2. Is a `writer-halt` experiment running? `regionpulse experiment list`.
3. Is the region's store readable? See [StoreUnreadable](#store-unreadable).

**Fix.** If an experiment caused it, let it expire or clear it. Otherwise restart the stack. The
writer is stateless and resumes on the next slot; the missed slots stay empty, and RPO evidence
records them as missing markers instead of hiding them.

<a id="region-not-ready"></a>
## RegionNotReady (critical)

**What it means.** The router's health checks fail for one region, so it no longer sends public
traffic there. The other region serves everything. This is the failover the lab exists to measure.

**Check.**
1. `regionpulse ops overview`: `router_answer` names the region the router sends traffic to, and `regions[].healthy` and `last_check` show which checks fail.
2. `curl -s http://127.0.0.1:8741/ready` (region-a) or `:8742` (region-b).

**Fix.** Resolve the cause (store, writer, injected fault). The router only sends traffic back after
the region passes the configured number of consecutive checks, so recovery is never instant by design.

<a id="store-unreadable"></a>
## StoreUnreadable (critical)

**What it means.** The regional store raised an error on a read. With SQLite this is usually a
locked, deleted or corrupt file; with the DynamoDB adapter it is a throttling or access error.

**Check.** The admin log (`/operator/v1/logs`, also in the console) has the exception class, and
`regions[].store_readable` in the overview is false.

**Fix.** Fix or replace the database file. Restores always go into a new store and never overwrite one:
`regionpulse ops restore --region <r>` rehearses that on a scratch copy and reports any missing keys first.

<a id="public-api-errors"></a>
## PublicApiErrors (warning)

**What it means.** More than the configured share of public requests to one region returned 5xx
for at least 10 s (the rule's `for_s`). Responses carry a correlation id (`x-correlation-id`) that matches the log.

**Check.** Find the correlation ids in the log, then check the store and the region's readiness.

**Fix.** Usually a symptom of [StoreUnreadable](#store-unreadable) or a `single-api` experiment.

<a id="remote-data-stale"></a>
## RemoteDataStale (warning)

**What it means.** One region shows the other region's streams as stale: replicated rows stopped
arriving, so its copy of the other region's history is older than the freshness bound.

**Check.** [ReplicationBacklog](#replication-backlog) usually fires as well. The public API marks
stale streams in `/v1/status` so readers are told, not misled.

**Fix.** Restore replication. Stale data is labelled; it is never shown as current.

<a id="replication-backlog"></a>
## ReplicationBacklog (warning)

**What it means.** The replication emulator is paused or holds more queued records than the limit.

**Check.** `regionpulse ops overview` shows `paused` and `pending` for each direction under `replication`.

**Fix.** Clear the `replication-pause` experiment if one runs. When replication resumes, queued records are
applied idempotently, so a backlog drains without duplicates.

<a id="store-conflicts"></a>
## StoreConflicts (critical)

**What it means.** A record arrived for a key that already holds a different payload. The store keeps
the first value and sets the newcomer aside; it never overwrites history.

**Check.** `regions[].conflicts` in the overview counts them. Writers only ever write their own region's keys,
so a conflict points at a misconfigured producer or a tampered import.

**Fix.** Find the producer. Do not delete the original row. Evidence bundles include the conflict count.

<a id="lab-experiment-active"></a>
## LabExperimentActive (info)

**What it means.** An approved lab fault is active. It is informational so that nobody mistakes an
experiment for a real outage.

**Check.** `regionpulse experiment list` shows the scenario, the target region and when it expires.

**Fix.** Nothing, unless you want to end it early: `regionpulse experiment stop --id EXP-001` or
`regionpulse experiment clear`.

## Backups and restore rehearsal

`regionpulse ops restore --region region-a` copies the region's store, restores it into a scratch
database and compares every key against the source. The result says how many keys were expected and
how many are missing. Run it after any change to the store schema.

# Changelog

All notable changes to this project are listed here. The format follows Keep a Changelog, and the project
uses semantic versioning.

## 1.0.0 (2026-12-18)

The lab now covers all eighteen capabilities of the design plan locally, with the AWS design as Terraform.

### Added
- History API `/v1/services/{id}/history` with region-bound cursors and schedule gaps, and an OpenAPI description.
- Status page: per-region uptime bars, service detail view, incident notices, stale snapshot handling.
- Operator console and admin API: routing, alerts, replication, region health, experiments, restore rehearsal, logs.
- `writer-halt` experiment, alongside `single-api` and `replication-pause`.
- Monitoring: Prometheus metrics with a closed label vocabulary and a series cap, redacted structured logs,
  eight alert rules with pending and firing states, and an [operations runbook](docs/operations.md).
- Backup and restore rehearsal into a new store, with gate G07.
- Evidence bundle v2: CSV exports, optional HMAC signature, safe zip export and import, `bundle verify`.
- Qualification gates G01-G12 in the report, with honest "local only" and "not run" states.
- `regionpulse trials` (seeded failover distribution) and `regionpulse bench` (read latency on 30 days of history).
- DynamoDB store adapter on a fake client, Lambda handlers, and an offline AWS planner (`aws preflight | tfvars | estimate`).
- Terraform for two regions in `infra/` and `regionpulse iac check` with eight static policy rules. Never applied.
- `local up --seed-days` for realistic history, `--bind` for containers.
- Dockerfile (non-root, read-only filesystem), `compose.yaml`, Makefile and `scripts/demo.sh`.
- GitHub Actions CI: lint, tests on Python 3.11-3.13, signed demo, trials, Terraform validate, Docker smoke test.
- Docs: architecture, four ADRs, API reference, benchmarks, plan-test traceability, infra notes.
- Tests: 68 to 372 in pytest, plus 16 Node tests for the browser models.

### Fixed
- The router forwarded upstream `Server`, `Date` and `Content-Length` headers, so they were sent twice.
- The OpenAPI description gave the incidents `limit` maximum as 50; the API accepts up to 100.

## 0.1.0b1 (2026-12-17)

First beta: the plan's local two-region vertical slice.

- Two regional stores with ownership rules and an async, pausable replicator
- Status projection with STALE/UNKNOWN handling and an aggregate
- Regional API (status, incidents, readiness) and an operator API for incidents
- Health-checked router with TTL caching that also serves the static page
- Self-expiring experiments (single API down, replication pause) with digest-bound approval
- Independent observer, recovery intervals, marker (RPO) checks, evidence bundles and HTML report
- `regionpulse demo` (simulated clock) and `regionpulse local up` (loopback servers)

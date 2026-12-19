# HTTP API

The full description is in [`src/regionpulse/openapi.json`](../src/regionpulse/openapi.json), also served at
`/v1/openapi.json`. Every public route is read-only and answers with `Cache-Control: no-store` and an
`x-correlation-id` header that matches the server log.

## Public routes (regional API and the shared hostname)

| Route | Purpose |
|---|---|
| `GET /live` | The process runs. Says nothing about data. |
| `GET /ready` | The local store is readable and no lab fault is active. The router health-checks this. |
| `GET /v1/status` | Current status per service and producer region, plus an aggregate. |
| `GET /v1/services/{service}/history?region=&limit=&cursor=` | Recent slots per producer region, newest first, with schedule gaps. `limit` is at most 100. |
| `GET /v1/incidents?limit=&state=&cursor=` | Incident notices as append-only chains. `state` is all, open or resolved; `limit` is at most 100. |
| `GET /v1/openapi.json` | The OpenAPI description. |

Example, trimmed:

```bash
curl -s http://127.0.0.1:8740/v1/status
```

```json
{
  "schema_version": 1,
  "served_region": "region-a",
  "aggregate": "OPERATIONAL",
  "stale_after_s": 15,
  "services": [
    {
      "service": "checkout-api",
      "status": "OPERATIONAL",
      "observations": [
        {"producer_region": "region-a", "state": "FRESH", "effective": "OPERATIONAL",
         "result": "ok", "slot": "2026-12-18T04:08:25Z", "age_s": 3},
        {"producer_region": "region-b", "state": "FRESH", "effective": "OPERATIONAL",
         "result": "ok", "slot": "2026-12-18T04:08:25Z", "age_s": 3}
      ]
    }
  ]
}
```

Status values: `OPERATIONAL`, `DEGRADED` (some producer sees failures), `UNAVAILABLE` (every producer sees
failures) and `UNKNOWN` (missing or stale evidence). Observation `state` is `FRESH`, `STALE` or `MISSING`.

History cursors are opaque and bound to one service and producer region. A cursor from another region, or an
edited one, gets `400 bad-cursor`.

## Errors

Errors use `application/problem+json`:

```json
{"type": "urn:regionpulse:problem:unknown-service", "title": "Unknown service", "status": 404,
 "detail": "That service is not configured.", "correlation_id": "a39b3b7c04d14fa9"}
```

| Status | Type suffix | When |
|---|---|---|
| 400 | `bad-query`, `bad-cursor`, `bad-json` | Unexpected parameters, a limit out of range, a tampered cursor, a body that is not JSON |
| 403 | `forbidden`, `bad-origin` | Operator route without the right token, or a request from another host or origin |
| 404 | `not-found`, `unknown-service` | No such route, service, experiment or region |
| 405 | `method-not-allowed` | Anything but GET on public routes |
| 500 | `payload-too-large` | A response would exceed 256 KiB (a safety stop, never expected) |
| 502 / 504 | `upstream-unreachable`, `upstream-timeout` | The router's cached answer points at a region that does not answer |
| 503 | `store-unavailable`, `lab-fault` | The region cannot read its store, or a lab fault is active |

## Operator API (admin listener, loopback only)

Every route needs the `x-regionpulse-operator` header with the token from `<data-dir>/operator.token`. The
listener only accepts a `Host` of `127.0.0.1:<admin port>` or `localhost:<admin port>`, which blocks DNS
rebinding and cross-origin requests. Operator routes are never reachable through the shared hostname.

| Route | Purpose |
|---|---|
| `GET /operator/v1/overview` | Routing, regions, replication, faults, experiments and alerts in one call |
| `GET /operator/v1/alerts` | Alert rules and their state |
| `GET /operator/v1/metrics` | Prometheus text format (`/metrics.json` for JSON) |
| `GET /operator/v1/logs` | Recent structured log records |
| `GET /operator/v1/experiments` | Experiments and their state |
| `POST /operator/v1/experiments/draft` | Draft an experiment: `{"scenario", "target_region", "duration_s"}` |
| `POST /operator/v1/experiments/{id}/approve` | Approve; returns the approval digest |
| `POST /operator/v1/experiments/{id}/start` | Start with `{"approval_digest"}` |
| `POST /operator/v1/experiments/{id}/stop` | Stop early |
| `POST /operator/v1/faults/clear` | Independent stop: remove every fault flag |
| `POST /operator/v1/restore/rehearse` | Restore rehearsal for `{"region"}` |
| `POST /operator/v1/synthetic` | Set a synthetic service's behaviour (lab knob) |
| `POST /regions/{region}/operator/v1/incidents` | Publish an incident event in that region |
| `GET /operator/v1/markers`, `GET /operator/v1/routing` | Replication markers and routing detail |
| `GET /console` | The operator console page (it asks for the token) |

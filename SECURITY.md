# Security

RegionPulse is a lab and a portfolio project. It is built to be safe to run on a laptop and to show how a
two-region status page should behave under failure. It is not a hosted service.

## Reporting a problem

Please open an issue on the repository with the steps to reproduce. Do not include real credentials, tokens or
personal data in the report. For anything sensitive, ask in an issue for a private channel first.

## What the code defends against

| Threat | Defence | Where |
|---|---|---|
| Someone on the network reaching the lab | Every listener binds to `127.0.0.1` by default. Docker publishes on loopback only. | `live.py`, `compose.yaml` |
| A web page in the browser calling the admin API (CSRF, DNS rebinding) | The admin listener only accepts a `Host` of `127.0.0.1:<port>` or `localhost:<port>` and a matching `Origin`, and every route needs the operator token header. | `live.py` |
| Operator token theft | Random per run, file mode 0600, compared in constant time, never in a URL. The console keeps it in `sessionStorage` only. | `live.py`, `api.py`, `web/console.js` |
| Operator routes exposed publicly | The router never forwards `/operator/...`. Incidents are published only through the admin listener. | `router.py` |
| Leaking private data in public responses | Responses are built from an allow-list of fields. Probe diagnostics stay in the store. Responses are capped at 256 KiB. | `api.py` |
| Cross-site scripting | Strict Content-Security-Policy, no inline script, no `innerHTML` with data, `textContent` only; incident text is plain text with a length cap. | `web/`, `api.py` |
| A tampered cursor scanning other data | Cursors are bound to one service and region and are checked on decode. | `api.py` |
| A stuck or forgotten fault | Every fault flag carries its own expiry, experiments need a digest-bound approval, durations are capped at 300 s, and `experiment clear` is an independent stop. | `experiment.py` |
| Tampered evidence | SHA-256 listing of every file, optional HMAC signature, metrics recomputed from the raw journal. | `evidence.py`, `report.py` |
| Malicious evidence zips | Import rejects absolute paths, `..`, symlinks, more than one root and a non-empty destination before extracting anything. | `evidence.py` |
| CSV formula injection when a bundle is opened in a spreadsheet | Cells starting with `=`, `+`, `-`, `@`, tab or carriage return are prefixed with `'`. | `evidence.py` |
| Secrets in logs | Structured logs redact values under keys such as token, secret, password and authorization, and truncate long values. | `monitoring.py` |
| Unbounded metric cardinality | Labels come from a closed vocabulary and the registry caps the number of series. | `monitoring.py` |
| Accidental cloud spend | Nothing calls AWS. Terraform is never applied by any command here. The preflight refuses a local manifest and the estimate refuses to guess prices. | `aws/plan.py`, `iac.py` |
| Container escape surface | Non-root user, read-only root filesystem, all capabilities dropped, `no-new-privileges`. | `Dockerfile`, `compose.yaml` |

## Known limits

- The HMAC signature shows a bundle was not edited after signing. It does not show who produced it, because
  anyone with the key can sign ([ADR 0003](docs/adr/0003-hmac-is-integrity-not-provenance.md)).
- The admin API uses a shared token, not per-user accounts or roles.
- The lab serves plain HTTP on loopback. A real deployment would terminate TLS at CloudFront and API Gateway.
- The Terraform has passed static checks only. It has not been applied or reviewed against a live account.

## Secrets in this repository

There are none. The example account id is a placeholder, the example domain is `example.com`, the price file
has no prices, and test signing keys are obviously fake strings such as `test-only-hmac-key-0123456789`.
`scripts/demo.sh` generates a throwaway signing key into the output folder at run time.

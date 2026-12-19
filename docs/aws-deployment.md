# Moving RegionPulse to AWS

The beta runs locally. This note explains how each local piece maps to the AWS design in the design plan, and what would have to be built. **Nothing in this repository deploys to AWS or calls an AWS API.** An AWS deployment costs money and needs your own account; the plan's budget guard (`aws.budget_usd_max` in `examples/aws-lab.example.json`) is there for that reason.

## Mapping

| Local piece | AWS piece | What changes |
|---|---|---|
| `RegionApp.handle` on loopback HTTP | API Gateway HTTP API + Lambda in each region | Use `regionpulse.lambda_adapter.make_handler`. It already turns an API Gateway v2 event into a `Request` and the `Response` back; that adapter is tested. |
| `RegionStore` (SQLite per region) | DynamoDB global table, multi-region eventual consistency | Done as `regionpulse.aws.dynamo.DynamoStore`. `put_local` is a conditional put (`attribute_not_exists(pk) AND attribute_not_exists(sk)`), so the replay and collision rules hold, and the same store contract tests run against it on a fake client. Ownership checks stay in code. |
| `ReplicationLink` | DynamoDB global table replication | Goes away; DynamoDB replicates. The replication-pause experiment becomes an AWS FIS action on the replica (or is dropped if FIS does not offer it for the table). |
| `RegionalWriter` loop | EventBridge Scheduler → Lambda per region | One scheduled invocation per slot. Duplicate deliveries are already handled: an existing slot is replayed, not probed again. |
| `HealthRouter` | Route 53 latency records with health checks on `/ready` | `failure_threshold` and `dns_answer_ttl_s` in the manifest become the health check's failure threshold and the record TTL. |
| Router serving `web/` | CloudFront with two S3 origins (origin failover) | Upload `src/regionpulse/web/` to both buckets. Keep the CSP as a response headers policy. |
| `ExperimentController` + fault flags | AWS FIS templates with stop conditions | Keep the draft → approve (digest) → start flow; FIS runs the action. Keep the self-expiring flag as a second, independent stop. |
| `regionpulse observe` | A runner outside both regions (another account, or a laptop) | Same journal format; point the targets at the regional API URLs and the shared hostname. |
| `examples/*.json` manifest | Terraform variables | The `aws-lab` profile already validates `account_id`, `public_domain` and `budget_usd_max`. |

## What this repository now includes

- `DynamoStore` and a fake DynamoDB client, tested with the same store contract as SQLite (`tests/test_store_contract.py`).
- Lambda entry points in `regionpulse.aws.handlers`: the public API and the scheduled writer.
- Terraform for the whole design in [`infra/`](../infra/README.md), checked by `regionpulse iac check` and by `terraform validate` in CI.
- `regionpulse aws preflight`, `tfvars` and `estimate`, which work offline.
- HMAC-signed evidence bundles (integrity, not provenance; see [ADR 0003](adr/0003-hmac-is-integrity-not-provenance.md)).

## Still not done

- Nothing has been applied. No test has run against real AWS, and the boto3 path in `DynamoStore` has only run against the fake client.
- AWS FIS experiment templates. The lab's self-expiring fault flags would stay as a second, independent stop.
- Lambda packaging (a build step that zips the package for `lambda_package`).
- An observer run from outside AWS, which is what gates G11 and G12 need.

## Order of work for a real deployment

1. Sandbox account, budget first. Check `regionpulse aws preflight` with real credentials.
2. Apply one region: table, Lambdas, HTTP API, scheduler. Run the store contract tests against DynamoDB Local or the real table.
3. Add the second region and the global table.
4. Route 53 health check and record, then CloudFront and the two buckets.
5. FIS templates for the three scenarios, with stop conditions and the approval flow.
6. Run the observer from outside AWS and compare its intervals with the local trials.

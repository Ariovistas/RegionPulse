# Infrastructure (Terraform, not applied)

This folder holds the AWS design from the design plan. **It has never been applied.** Applying it
creates billable resources in your own AWS account, so read every file first.

```
versions.tf, providers.tf   Terraform and AWS provider pins; one provider per region, account pinned
variables.tf                inputs, with validation (approved regions, budget cap, timings)
main.tf                     wires the modules together for two regions
modules/table               DynamoDB global table, point-in-time recovery, deletion protection
modules/regional_app        writer and API Lambdas, HTTP API, EventBridge Scheduler, least-privilege IAM
modules/routing             Route 53 health check on /ready and the public record
modules/static_site         two private S3 buckets, CloudFront with origin failover and a CSP headers policy
modules/observability       AWS Budgets cost budget and a CloudWatch alarm
terraform.tfvars.example.json   placeholder values only (fake account id, example.com domain)
```

## Checks that run without AWS

```bash
regionpulse iac check --dir infra          # eight static policy rules, P01-P08
regionpulse aws preflight                  # manifest checks; the credentials check says "not run"
regionpulse aws tfvars --out terraform.tfvars.json
regionpulse aws estimate --prices my-prices.json   # request counts; totals stay unknown without prices
```

CI also runs `terraform fmt -check`, `terraform init -backend=false` and `terraform validate`. None of these
contact AWS.

| Rule | What it refuses |
|---|---|
| P01 | Creating or deleting a hosted zone (the zone must already exist) |
| P02 | Public S3 buckets or ACLs, or a bucket without a public access block |
| P03 | Wildcard actions, or write actions on every resource |
| P04 | Regions outside the approved list |
| P05 | No budget |
| P06 | A provider without a pinned account id or default tags |
| P07 | A global table without `prevent_destroy`, or with point-in-time recovery off |
| P08 | Credentials written into the configuration |

## If you do apply it

1. Use a sandbox account. Set `budget_usd_max` low and a real `budget_alert_email`.
2. Build the Lambda package (`pip install . -t build/ && zip`) and point `lambda_package` at it.
3. `terraform plan -out plan.bin`, read the plan, then `terraform apply plan.bin`.
4. Run `regionpulse observe` from outside AWS against the regional URLs and the public hostname.
5. `terraform destroy` when you are done, then check the console for anything left behind.

Gates G11 and G12 in the evidence report stay "not run" until such a run is recorded.

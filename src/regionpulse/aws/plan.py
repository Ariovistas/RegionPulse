"""Offline AWS planning: preflight checks, Terraform variables, usage quantities and the apply approval.

Nothing here creates, changes or reads a paid resource. ``preflight`` can take an STS-shaped client
(``get_caller_identity``) to confirm the account; without one the account check is reported as not run.
Prices are NOT built in: the operator supplies them in a price file, and any missing price makes the
estimate say "price not supplied" instead of inventing a number.
"""

from __future__ import annotations

import json
from typing import Any

from ..canonical import digest

APPROVED_REGIONS = frozenset({"us-east-1", "us-east-2", "us-west-2", "eu-west-1", "eu-central-1", "ap-southeast-2"})
BUDGET_CEILING_USD = 50.0
REQUIRED_TAGS = {"project": "regionpulse", "managed-by": "terraform", "data-classification": "synthetic"}
PRICE_KEYS = ("lambda_requests_per_million", "lambda_gb_second", "dynamodb_write_request_per_million",
              "dynamodb_replicated_write_per_million", "dynamodb_read_request_per_million",
              "route53_health_check_month", "scheduler_invocations_per_million", "http_api_requests_per_million")


def preflight(manifest, sts_client=None) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    def add(name: str, ok: bool | None, detail: str) -> None:
        checks.append({"check": name, "result": "pass" if ok else ("not run" if ok is None else "fail"), "detail": detail})

    add("profile is aws-lab", manifest.profile == "aws-lab", f"profile={manifest.profile}")
    unapproved = [r for r in manifest.regions if r not in APPROVED_REGIONS]
    add("regions are on the approved list", not unapproved,
        "ok" if not unapproved else f"not approved: {', '.join(unapproved)}")
    add("two different regions", len(set(manifest.regions)) == 2, ", ".join(manifest.regions))
    budget = (manifest.aws or {}).get("budget_usd_max")
    add("budget cap set and under the lab ceiling", isinstance(budget, (int, float)) and 0 < budget <= BUDGET_CEILING_USD,
        f"budget_usd_max={budget}, ceiling={BUDGET_CEILING_USD}")
    add("max experiment is bounded", manifest.max_experiment_s <= 900, f"max_experiment_s={manifest.max_experiment_s}")
    account = (manifest.aws or {}).get("account_id")
    if sts_client is None:
        add("credentials match the manifest account", None, "no credentials given (offline); nothing was contacted")
    else:
        try:
            seen = sts_client.get_caller_identity()["Account"]
            add("credentials match the manifest account", seen == account,
                "match" if seen == account else "credentials belong to a different account than the manifest")
        except Exception as exc:  # report, never crash the preflight
            add("credentials match the manifest account", False, f"identity call failed: {exc.__class__.__name__}")
    ok = all(c["result"] == "pass" for c in checks)
    return {"ok": ok, "ready_to_plan": ok, "checks": checks,
            "note": "preflight never creates resources; `terraform apply` stays a manual, approved step"}


def tfvars(manifest) -> dict[str, Any]:
    if manifest.profile != "aws-lab":
        raise ValueError("terraform variables come from an aws-lab manifest")
    a, b = manifest.regions
    return {
        "primary_region": a, "secondary_region": b, "services": list(manifest.services),
        "account_id": manifest.aws["account_id"], "public_domain": manifest.aws["public_domain"],
        "budget_usd_max": manifest.aws["budget_usd_max"], "probe_period_s": manifest.probe_period_s,
        "health_check_failure_threshold": manifest.health_failure_threshold,
        "dns_answer_ttl_s": manifest.dns_answer_ttl_s, "max_experiment_s": manifest.max_experiment_s,
        "retention_days": manifest.retention_days, "tags": dict(REQUIRED_TAGS),
        "manifest_digest": manifest.digest,
    }


def usage(manifest, days: float = 30, observer_period_s: int | None = None) -> dict[str, float]:
    """Request and item counts the lab would generate in ``days``. Pure arithmetic from the manifest."""
    regions = len(manifest.regions)
    services = len(manifest.services)
    slots = days * 86400 / manifest.probe_period_s
    obs_period = observer_period_s or manifest.observer_period_s
    observer_requests = days * 86400 / obs_period * (regions + 1)
    health_checks = regions
    writes = slots * regions * (services + 1)
    return {
        "scheduler_invocations": slots * regions,
        "lambda_requests": slots * regions + observer_requests,
        "lambda_gb_seconds": (slots * regions * 0.5 + observer_requests * 0.05) * 0.256,
        "http_api_requests": observer_requests,
        "dynamodb_write_requests": writes,
        "dynamodb_replicated_writes": writes,
        "dynamodb_read_requests": observer_requests * (services * regions + 2),
        "route53_health_check_months": health_checks * days / 30,
    }


def estimate(manifest, prices: dict[str, Any], days: float = 30) -> dict[str, Any]:
    q = usage(manifest, days)
    per = {
        "lambda_requests": ("lambda_requests_per_million", 1e6),
        "lambda_gb_seconds": ("lambda_gb_second", 1),
        "http_api_requests": ("http_api_requests_per_million", 1e6),
        "dynamodb_write_requests": ("dynamodb_write_request_per_million", 1e6),
        "dynamodb_replicated_writes": ("dynamodb_replicated_write_per_million", 1e6),
        "dynamodb_read_requests": ("dynamodb_read_request_per_million", 1e6),
        "route53_health_check_months": ("route53_health_check_month", 1),
        "scheduler_invocations": ("scheduler_invocations_per_million", 1e6),
    }
    lines, total, missing = [], 0.0, []
    for item, (key, unit) in per.items():
        price = prices.get(key)
        if not isinstance(price, (int, float)) or isinstance(price, bool):
            missing.append(key)
            lines.append({"item": item, "quantity": round(q[item], 2), "price_key": key, "cost_usd": None})
            continue
        cost = q[item] / unit * price
        total += cost
        lines.append({"item": item, "quantity": round(q[item], 2), "price_key": key, "cost_usd": round(cost, 4)})
    budget = (manifest.aws or {}).get("budget_usd_max")
    complete = not missing
    return {"days": days, "lines": lines, "total_usd": round(total, 4) if complete else None,
            "missing_prices": missing, "budget_usd_max": budget,
            "within_budget": (total <= budget) if (complete and isinstance(budget, (int, float))) else None,
            "note": "quantities are computed; prices are whatever the operator supplied, with no free-tier credit "
                    "applied. A missing price leaves the total unknown rather than guessed."}


def apply_approval(manifest, plan_summary: str, approver: str, expires_at: float) -> dict[str, Any]:
    """Digest an operator signs off before a manual `terraform apply` (G10). Binds manifest + plan text."""
    scope = {"manifest_digest": manifest.digest, "plan_sha": digest({"plan": plan_summary}),
             "approver": approver, "expires_at": expires_at, "budget_usd_max": (manifest.aws or {}).get("budget_usd_max")}
    return {**scope, "digest": digest(scope)}


def load_prices(path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    unknown = set(data) - set(PRICE_KEYS) - {"_comment", "currency", "source", "as_of"}
    if unknown:
        raise ValueError(f"unknown price keys: {sorted(unknown)}")
    return data

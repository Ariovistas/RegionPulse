"""RP-C001: deployment manifest validation and canonical digest.

The manifest is the single source of truth for regions, services and time bounds.
Unknown fields, ambiguous units and missing safety limits are rejected with exact paths.
The local profile never needs (or touches) cloud credentials.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .canonical import digest

SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
ACCOUNT_RE = re.compile(r"^[0-9]{12}$")
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

_INT_FIELDS: dict[str, tuple[bool, int, int, int | None]] = {
    # name: (required, default, min, max)
    "probe_period_s": (True, 60, 1, 3600),
    "stale_after_s": (True, 180, 2, 86400),
    "future_skew_s": (False, 5, 0, 60),
    "probe_timeout_s": (False, 3, 1, 3),
    "observer_period_s": (False, 5, 1, 60),
    "observer_timeout_s": (False, 2, 1, 10),
    "health_check_period_s": (False, 10, 1, 60),
    "health_failure_threshold": (False, 2, 1, 10),
    "dns_answer_ttl_s": (False, 30, 0, 300),
    "sustained_successes": (False, 3, 1, 20),
    "max_experiment_s": (True, 300, 1, 300),
    "retention_days": (False, 30, 1, 365),
}
_TOP_FIELDS = {"schema_version", "profile", "regions", "services", "local_ports", "aws"} | set(_INT_FIELDS)
_AWS_FIELDS = {"account_id", "public_domain", "budget_usd_max"}


class ManifestError(ValueError):
    def __init__(self, errors: list[tuple[str, str]]):
        self.errors = errors
        super().__init__("; ".join(f"{p}: {m}" for p, m in errors))


@dataclass(frozen=True)
class Manifest:
    profile: str
    regions: tuple[str, str]
    services: tuple[str, ...]
    probe_period_s: int
    stale_after_s: int
    future_skew_s: int
    probe_timeout_s: int
    observer_period_s: int
    observer_timeout_s: int
    health_check_period_s: int
    health_failure_threshold: int
    dns_answer_ttl_s: int
    sustained_successes: int
    max_experiment_s: int
    retention_days: int
    local_ports: dict[str, int] = field(default_factory=dict)
    aws: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def digest(self) -> str:
        return digest(self.raw)

    def other_region(self, region: str) -> str:
        a, b = self.regions
        if region == a:
            return b
        if region == b:
            return a
        raise KeyError(region)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_manifest(data: Any) -> Manifest:
    errors: list[tuple[str, str]] = []
    if not isinstance(data, dict):
        raise ManifestError([("$", "manifest must be a JSON object")])

    for key in sorted(set(data) - _TOP_FIELDS):
        errors.append((f"$.{key}", "unknown field"))

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(("$.schema_version", f"must be {SCHEMA_VERSION}"))

    profile = data.get("profile")
    if profile not in ("local", "aws-lab"):
        errors.append(("$.profile", "must be 'local' or 'aws-lab'"))

    regions = data.get("regions")
    if not isinstance(regions, list) or len(regions) != 2:
        errors.append(("$.regions", "must list exactly two regions"))
        regions = []
    else:
        for i, r in enumerate(regions):
            if not isinstance(r, str) or not ID_RE.match(r):
                errors.append((f"$.regions[{i}]", "must be a lower-case id like 'region-a' or 'us-east-1'"))
        if len(set(map(str, regions))) != len(regions):
            errors.append(("$.regions", "regions must be distinct"))

    services = data.get("services")
    if not isinstance(services, list) or not 1 <= len(services) <= 8:
        errors.append(("$.services", "must list 1 to 8 synthetic service ids"))
        services = []
    else:
        for i, s in enumerate(services):
            if not isinstance(s, str) or not ID_RE.match(s):
                errors.append((f"$.services[{i}]", "must be a lower-case id like 'checkout-api'"))
        if len(set(map(str, services))) != len(services):
            errors.append(("$.services", "service ids must be distinct"))

    values: dict[str, int] = {}
    for name, (required, default, lo, hi) in _INT_FIELDS.items():
        if name not in data:
            if required:
                errors.append((f"$.{name}", "required (integer seconds or count)"))
            values[name] = default
            continue
        v = data[name]
        if not _is_int(v):
            errors.append((f"$.{name}", "must be an integer (no strings, floats or units)"))
            values[name] = default
            continue
        if v < lo or (hi is not None and v > hi):
            errors.append((f"$.{name}", f"must be between {lo} and {hi}"))
        values[name] = v

    if values["stale_after_s"] < 2 * values["probe_period_s"]:
        errors.append(("$.stale_after_s", "must be at least two probe periods"))
    if values["observer_timeout_s"] > values["observer_period_s"]:
        errors.append(("$.observer_timeout_s", "must not exceed observer_period_s"))

    local_ports: dict[str, int] = {}
    if "local_ports" in data:
        lp = data["local_ports"]
        if profile != "local":
            errors.append(("$.local_ports", "only allowed in the local profile"))
        elif not isinstance(lp, dict):
            errors.append(("$.local_ports", "must be an object"))
        else:
            expected = {"router", "admin", "synthetic", *map(str, regions)}
            for k in sorted(set(lp) - expected):
                errors.append((f"$.local_ports.{k}", "unknown field"))
            for k in sorted(expected - set(lp)):
                errors.append((f"$.local_ports.{k}", "required"))
            for k, v in lp.items():
                if not _is_int(v) or not 1024 <= v <= 65535:
                    errors.append((f"$.local_ports.{k}", "must be an integer port 1024-65535"))
            used = [v for k, v in lp.items() if k != "synthetic"]
            if _is_int(lp.get("synthetic")):
                # one synthetic service port per region: synthetic, synthetic + 1
                used += [lp["synthetic"] + i for i in range(len(regions))]
            if len(set(used)) != len(used):
                errors.append(("$.local_ports", "ports must be distinct (synthetic uses synthetic and synthetic+1)"))
            local_ports = dict(lp)

    aws: dict[str, Any] = {}
    if profile == "aws-lab":
        a = data.get("aws")
        if not isinstance(a, dict):
            errors.append(("$.aws", "aws-lab needs account_id, public_domain and budget_usd_max"))
        else:
            for k in sorted(set(a) - _AWS_FIELDS):
                errors.append((f"$.aws.{k}", "unknown field"))
            if not isinstance(a.get("account_id"), str) or not ACCOUNT_RE.match(a["account_id"]):
                errors.append(("$.aws.account_id", "must be a 12-digit account id string"))
            if not isinstance(a.get("public_domain"), str) or not DOMAIN_RE.match(a["public_domain"]):
                errors.append(("$.aws.public_domain", "must be an operator-owned DNS name"))
            b = a.get("budget_usd_max")
            if not (_is_int(b) or isinstance(b, float)) or isinstance(b, bool) or b <= 0:
                errors.append(("$.aws.budget_usd_max", "must be a positive number you approve; there is no default"))
            aws = dict(a)
    elif "aws" in data:
        errors.append(("$.aws", "only allowed in the aws-lab profile"))

    if errors:
        raise ManifestError(errors)

    return Manifest(
        profile=profile,
        regions=(regions[0], regions[1]),
        services=tuple(services),
        local_ports=local_ports,
        aws=aws,
        raw=json.loads(json.dumps(data)),
        **values,
    )


def load_manifest(path: str | Path) -> Manifest:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ManifestError([("$", f"invalid JSON: {exc.msg} at line {exc.lineno}")]) from None
    return validate_manifest(data)


def default_local_manifest() -> Manifest:
    """The plan's defaults, used by the simulated demo."""
    return validate_manifest(
        {
            "schema_version": 1,
            "profile": "local",
            "regions": ["region-a", "region-b"],
            "services": ["checkout-api", "search-api"],
            "probe_period_s": 60,
            "stale_after_s": 180,
            "future_skew_s": 5,
            "probe_timeout_s": 3,
            "observer_period_s": 5,
            "observer_timeout_s": 2,
            "health_check_period_s": 10,
            "health_failure_threshold": 2,
            "dns_answer_ttl_s": 30,
            "sustained_successes": 3,
            "max_experiment_s": 300,
            "retention_days": 30,
        }
    )

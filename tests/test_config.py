import json
from pathlib import Path

import pytest

from regionpulse.config import ManifestError, load_manifest, validate_manifest

ROOT = Path(__file__).resolve().parents[1]


def base(**over):
    d = {"schema_version": 1, "profile": "local", "regions": ["region-a", "region-b"],
         "services": ["checkout-api"], "probe_period_s": 60, "stale_after_s": 180, "max_experiment_s": 300}
    d.update(over)
    return d


def paths(exc):
    return {p for p, _ in exc.value.errors}


def test_t01a_rejects_duplicate_regions_missing_duration_and_unknown_fields():
    d = base(regions=["region-a", "region-a"], surprise=True)
    del d["probe_period_s"]
    with pytest.raises(ManifestError) as exc:
        validate_manifest(d)
    assert {"$.regions", "$.probe_period_s", "$.surprise"} <= paths(exc)


@pytest.mark.parametrize("value", ["60", 60.0, True, "60s"])
def test_durations_must_be_plain_integers(value):
    with pytest.raises(ManifestError) as exc:
        validate_manifest(base(probe_period_s=value))
    assert "$.probe_period_s" in paths(exc)


def test_stale_threshold_must_cover_two_periods_and_experiments_are_capped():
    with pytest.raises(ManifestError) as exc:
        validate_manifest(base(stale_after_s=90, max_experiment_s=301))
    assert {"$.stale_after_s", "$.max_experiment_s"} <= paths(exc)


def test_aws_lab_needs_account_domain_and_budget_and_local_cannot_carry_aws():
    with pytest.raises(ManifestError) as exc:
        validate_manifest(base(profile="aws-lab", aws={"account_id": "123"}))
    assert {"$.aws.account_id", "$.aws.public_domain", "$.aws.budget_usd_max"} <= paths(exc)
    with pytest.raises(ManifestError) as exc:
        validate_manifest(base(aws={"account_id": "000000000000"}))
    assert "$.aws" in paths(exc)


def test_local_ports_must_be_complete_and_distinct():
    ports = {"router": 9000, "admin": 9009, "synthetic": 9003, "region-a": 9001, "region-b": 9004}
    with pytest.raises(ManifestError) as exc:
        validate_manifest(base(local_ports=ports))  # synthetic+1 == region-b
    assert "$.local_ports" in paths(exc)


def test_digest_is_canonical_and_examples_validate():
    a = validate_manifest(base())
    b = validate_manifest(json.loads(json.dumps(dict(reversed(list(base().items()))))))
    assert a.digest == b.digest and a.digest.startswith("sha256:")
    assert validate_manifest(base(stale_after_s=240)).digest != a.digest
    for name in ("local.json", "local-fast.json", "aws-lab.example.json"):
        load_manifest(ROOT / "examples" / name)

"""AWS phase, offline: preflight, Terraform variables, usage/cost estimate, apply approval and the Lambda handlers
running on the fake DynamoDB client. Nothing here contacts AWS."""
import json
from pathlib import Path

import pytest

from regionpulse.aws import plan
from regionpulse.aws.fake_dynamo import FakeClientError, FakeDynamoClient
from regionpulse.aws.handlers import build_public_api, build_scheduled_writer
from regionpulse.config import load_manifest
from regionpulse.transport import InProcessEndpoint, Response

ROOT = Path(__file__).parent.parent


@pytest.fixture
def aws_manifest():
    return load_manifest(ROOT / "examples" / "aws-lab.example.json")


class FakeSts:
    def __init__(self, account=None, boom=False):
        self.account, self.boom = account, boom

    def get_caller_identity(self):
        if self.boom:
            raise RuntimeError("no network in tests")
        return {"Account": self.account}


def checks(res):
    return {c["check"]: c["result"] for c in res["checks"]}


def test_preflight_offline_reports_not_run(aws_manifest):
    res = plan.preflight(aws_manifest)
    assert not res["ok"] and checks(res)["credentials match the manifest account"] == "not run"
    assert sum(1 for v in checks(res).values() if v == "pass") == 5


def test_preflight_with_matching_identity(aws_manifest):
    res = plan.preflight(aws_manifest, FakeSts("000000000000"))
    assert res["ok"] and res["ready_to_plan"]


def test_preflight_wrong_account_fails(aws_manifest):
    res = plan.preflight(aws_manifest, FakeSts("111111111111"))
    assert not res["ok"] and checks(res)["credentials match the manifest account"] == "fail"


def test_preflight_identity_error_is_reported(aws_manifest):
    res = plan.preflight(aws_manifest, FakeSts(boom=True))
    c = [c for c in res["checks"] if c["check"].startswith("credentials")][0]
    assert c["result"] == "fail" and "RuntimeError" in c["detail"]


def test_preflight_local_manifest_fails(manifest):
    res = plan.preflight(manifest)
    assert checks(res)["profile is aws-lab"] == "fail"


def test_tfvars(aws_manifest):
    v = plan.tfvars(aws_manifest)
    assert v["primary_region"] == "us-east-1" and v["secondary_region"] == "us-west-2"
    assert v["tags"] == plan.REQUIRED_TAGS and v["manifest_digest"] == aws_manifest.digest
    assert v["budget_usd_max"] == 5


def test_tfvars_refuses_local_profile(manifest):
    with pytest.raises(ValueError):
        plan.tfvars(manifest)


def test_tfvars_keys_match_terraform_variables(aws_manifest):
    tf = (ROOT / "infra" / "variables.tf").read_text()
    for key in plan.tfvars(aws_manifest):
        assert f'variable "{key}"' in tf, key


def test_usage_is_arithmetic(aws_manifest):
    u = plan.usage(aws_manifest, days=30)
    slots = 30 * 86400 / 60
    assert u["scheduler_invocations"] == slots * 2
    assert u["dynamodb_write_requests"] == slots * 2 * 3  # 2 services + heartbeat per region
    assert u["route53_health_check_months"] == 2


def test_estimate_without_prices_is_unknown(aws_manifest):
    res = plan.estimate(aws_manifest, {}, days=30)
    assert res["total_usd"] is None and res["within_budget"] is None
    assert set(res["missing_prices"]) == set(plan.PRICE_KEYS)


def test_estimate_with_test_prices(aws_manifest):
    prices = dict.fromkeys(plan.PRICE_KEYS, 1.0)  # made-up round numbers, not AWS prices
    res = plan.estimate(aws_manifest, prices, days=30)
    assert res["total_usd"] is not None and res["missing_prices"] == []
    assert res["within_budget"] == (res["total_usd"] <= 5)


def test_estimate_one_missing_price_hides_total(aws_manifest):
    prices = dict.fromkeys(plan.PRICE_KEYS, 0.0)
    prices["lambda_gb_second"] = None
    assert plan.estimate(aws_manifest, prices)["total_usd"] is None


def test_estimate_ignores_boolean_prices(aws_manifest):
    prices = dict.fromkeys(plan.PRICE_KEYS, True)
    assert plan.estimate(aws_manifest, prices)["total_usd"] is None


def test_example_price_file_has_no_prices():
    data = plan.load_prices(ROOT / "examples" / "aws-prices.example.json")
    assert all(data[k] is None for k in plan.PRICE_KEYS)


def test_load_prices_rejects_unknown_keys(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"made_up_price": 1}))
    with pytest.raises(ValueError):
        plan.load_prices(p)


def test_apply_approval_binds_plan_text(aws_manifest):
    a = plan.apply_approval(aws_manifest, "Plan: 40 to add", "operator", 1_800_000_000)
    b = plan.apply_approval(aws_manifest, "Plan: 41 to add", "operator", 1_800_000_000)
    assert a["digest"] != b["digest"] and a["manifest_digest"] == aws_manifest.digest


# -- fake DynamoDB client --------------------------------------------------------------------
def test_fake_client_condition_and_errors():
    c = FakeDynamoClient("us-east-1")
    c.create_table(TableName="t", KeySchema=[])
    item = {"pk": {"S": "a"}, "sk": {"S": "1"}}
    cond = "attribute_not_exists(pk) AND attribute_not_exists(sk)"
    c.put_item(TableName="t", Item=item, ConditionExpression=cond)
    with pytest.raises(FakeClientError) as e:
        c.put_item(TableName="t", Item=item, ConditionExpression=cond)
    assert e.value.response["Error"]["Code"] == "ConditionalCheckFailedException"
    with pytest.raises(FakeClientError):
        c.get_item(TableName="missing", Key=item)
    with pytest.raises(FakeClientError):
        c.query(TableName="t", KeyConditionExpression="sk = :x", ExpressionAttributeValues={":x": {"S": "1"}})


def test_fake_client_fail_next_injects_throttle():
    c = FakeDynamoClient("us-east-1")
    c.create_table(TableName="t", KeySchema=[])
    c.fail_next = "ProvisionedThroughputExceededException"
    with pytest.raises(FakeClientError) as e:
        c.get_item(TableName="t", Key={"pk": {"S": "a"}, "sk": {"S": "1"}})
    assert e.value.response["Error"]["Code"] == "ProvisionedThroughputExceededException"
    assert c.get_item(TableName="t", Key={"pk": {"S": "a"}, "sk": {"S": "1"}}) == {}


def test_dynamo_store_maps_throttle_to_unavailable(clock):
    from regionpulse.aws.dynamo import DynamoStore
    from regionpulse.store import StoreUnavailable

    c = FakeDynamoClient("us-east-1")
    s = DynamoStore.create_local(c, "us-east-1", clock)
    c.fail_next = "ProvisionedThroughputExceededException"
    with pytest.raises(StoreUnavailable):
        s.get("OBS#x#us-east-1", "s1")


# -- Lambda handlers on the fake ------------------------------------------------------------
@pytest.fixture
def env(aws_manifest):
    raw = json.loads((ROOT / "examples" / "aws-lab.example.json").read_text())
    return {"REGIONPULSE_REGION": "us-east-1", "REGIONPULSE_MANIFEST": json.dumps(raw),
            "REGIONPULSE_EVENTS_TABLE": "regionpulse-events"}


@pytest.fixture
def clients():
    made = {}

    def factory(region):
        if region not in made:
            from regionpulse.aws.dynamo import DynamoStore
            from regionpulse.clock import SimClock

            made[region] = FakeDynamoClient(region)
            DynamoStore.create_local(made[region], region, SimClock(0))  # creates the tables
        return made[region]

    return factory


def test_handler_env_rejects_unknown_region(env, clients):
    env["REGIONPULSE_REGION"] = "eu-west-1"
    with pytest.raises(ValueError):
        build_public_api(clients, env)


def test_scheduled_writer_then_public_api(env, clients, clock):
    synth = InProcessEndpoint("synthetic", lambda req: Response(200, {"content-type": "application/json"},
                                                                b'{"status":"ok"}'))
    writer = build_scheduled_writer(clients, synth, env, clock)
    out = writer({"scheduled_at": "2026-12-17T10:00:00Z"}, None)
    assert out["region"] == "us-east-1" and {a["status"] for a in out["acks"]} == {"created"}
    again = writer({"scheduled_at": "2026-12-17T10:00:00Z"}, None)
    assert {a["status"] for a in again["acks"]} == {"replay"}
    api = build_public_api(clients, env, clock)
    res = api({"rawPath": "/v1/status", "requestContext": {"http": {"method": "GET"}}}, None)
    body = json.loads(res["body"])
    assert res["statusCode"] == 200 and body["served_region"] == "us-east-1"
    live = api({"rawPath": "/live", "requestContext": {"http": {"method": "GET"}}}, None)
    assert live["statusCode"] == 200

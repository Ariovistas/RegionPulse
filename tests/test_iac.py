"""T17A: local policy checks on the Terraform in infra/ (never applied). Every rule has a failing case."""
from pathlib import Path

import pytest

from regionpulse.iac import check_dir, check_texts, parse_blocks

INFRA = Path(__file__).parent.parent / "infra"


def files():
    return {str(p.relative_to(INFRA)): p.read_text() for p in sorted(INFRA.rglob("*.tf"))}


def failed_rules(fs):
    return {f["rule"] for f in check_texts(fs)["findings"]}


def test_t17a_repository_infra_passes():
    res = check_dir(INFRA)
    assert res["ok"], res["findings"]
    assert res["blocks"] > 30 and all(r["result"] == "pass" for r in res["rules"])
    assert {r["rule"] for r in res["rules"]} == {f"P0{i}" for i in range(1, 9)}


def test_check_dir_without_tf_files(tmp_path):
    with pytest.raises(FileNotFoundError):
        check_dir(tmp_path)


def test_parse_blocks_handles_nesting_and_strings():
    text = 'resource "aws_x" "a" {\n  tags = { k = "}" }\n  nested { y = 1 }\n}\nmodule "m" {\n  source = "./m"\n}\n'
    blocks = parse_blocks(text, "t.tf")
    assert [(b.kind, b.type, b.name) for b in blocks] == [("resource", "aws_x", "a"), ("module", "m", "")]
    assert "nested" in blocks[0].body and blocks[1].line == 5


def mutate(path, old, new, count=1):
    fs = files()
    assert old in fs[path], f"{old!r} not in {path}"
    fs[path] = fs[path].replace(old, new, count)
    return fs


def test_p01_creating_a_hosted_zone_fails():
    fs = files()
    fs["extra.tf"] = 'resource "aws_route53_zone" "new" {\n  name = "example.com"\n}\n'
    assert "P01" in failed_rules(fs)


def test_p02_public_access_flag_off_fails():
    fs = mutate("modules/static_site/main.tf", "block_public_policy     = true", "block_public_policy     = false")
    assert "P02" in failed_rules(fs)


def test_p02_bucket_without_block_fails():
    fs = files()
    fs["extra.tf"] = 'resource "aws_s3_bucket" "loose" {\n  bucket = "x"\n}\n'
    assert "P02" in failed_rules(fs)


def test_p02_public_acl_fails():
    fs = files()
    fs["extra.tf"] = 'resource "aws_s3_bucket_acl" "a" {\n  acl = "public-read"\n}\n'
    assert "P02" in failed_rules(fs)


def test_p03_wildcard_action_fails():
    fs = mutate("modules/regional_app/main.tf", '"dynamodb:GetItem", "dynamodb:Query", "dynamodb:DescribeTable"',
                '"dynamodb:*"')
    assert "P03" in failed_rules(fs)


def test_p03_write_on_every_resource_fails():
    fs = files()
    fs["extra.tf"] = ('data "aws_iam_policy_document" "bad" {\n  statement {\n    actions   = ["dynamodb:PutItem"]\n'
                      '    resources = ["*"]\n  }\n}\n')
    assert "P03" in failed_rules(fs)


def test_p03_deny_statements_are_allowed_to_be_broad():
    fs = files()
    fs["extra.tf"] = ('data "aws_iam_policy_document" "guard" {\n  statement {\n    effect    = "Deny"\n'
                      '    actions   = ["dynamodb:DeleteTable"]\n    resources = ["*"]\n  }\n}\n')
    assert "P03" not in failed_rules(fs)


def test_p03_inline_star_policy_fails():
    fs = files()
    fs["extra.tf"] = 'resource "aws_iam_role_policy" "p" {\n  policy = jsonencode({ "Action" : "*" })\n}\n'
    assert "P03" in failed_rules(fs)


def test_p04_unapproved_region_fails():
    fs = files()
    fs["extra.tf"] = 'provider "aws" {\n  alias = "x"\n  region = "sa-east-1"\n  allowed_account_ids = []\n  default_tags {}\n}\n'
    assert "P04" in failed_rules(fs)


def test_p05_missing_budget_fails():
    fs = files()
    fs["modules/observability/main.tf"] = fs["modules/observability/main.tf"].replace("aws_budgets_budget", "aws_other")
    assert "P05" in failed_rules(fs)


def test_p06_provider_without_account_pin_fails():
    fs = mutate("providers.tf", "allowed_account_ids = [var.account_id]", "", 1)
    assert "P06" in failed_rules(fs)


def test_p06_no_provider_fails():
    assert "P06" in failed_rules({"a.tf": 'resource "aws_budgets_budget" "b" {\n}\n'})


def test_p07_unprotected_global_table_fails():
    fs = mutate("modules/table/main.tf", "prevent_destroy = true", "prevent_destroy = false")
    assert "P07" in failed_rules(fs)


def test_p07_pitr_off_fails():
    fs = files()
    text = fs["modules/table/main.tf"]
    fs["modules/table/main.tf"] = text.replace("point_in_time_recovery {\n    enabled = true",
                                               "point_in_time_recovery {\n    enabled = false")
    assert fs["modules/table/main.tf"] != text
    assert "P07" in failed_rules(fs)


@pytest.mark.parametrize("line", ['  aws_secret_access_key = "x"', '  password = "hunter2"',
                                  '  key = "' + "AKIA" + "Q" * 16 + '"'])
def test_p08_credentials_fail(line):
    fs = files()
    fs["extra.tf"] = 'locals {\n' + line + '\n}\n'
    assert "P08" in failed_rules(fs)


def test_comments_are_ignored():
    fs = files()
    fs["extra.tf"] = '# resource "aws_route53_zone" "x" {}\n// password = "nope"\n'
    assert check_texts(fs)["ok"]


def test_tfvars_example_uses_fake_account():
    import json

    v = json.loads((INFRA / "terraform.tfvars.example.json").read_text())
    assert v["account_id"] == "000000000000" and v["public_domain"].endswith("example.com")

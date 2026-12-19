"""Command line: every offline command runs from the parser, with exit codes that CI can rely on."""
import json
import shutil
from pathlib import Path

import pytest
from conftest import TEST_KEY

from regionpulse.cli import build_parser, main

ROOT = Path(__file__).parent.parent


@pytest.fixture
def keyfile(tmp_path):
    p = tmp_path / "k.key"
    p.write_bytes(TEST_KEY)
    return p


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and "1.0.0" in capsys.readouterr().out


def test_help_lists_new_commands():
    text = build_parser().format_help()
    for cmd in ("demo", "trials", "bench", "bundle", "iac", "aws", "local", "ops", "report"):
        assert cmd in text


def test_config_validate_examples(capsys):
    for name in ("local.json", "local-fast.json", "aws-lab.example.json"):
        assert main(["config", "validate", "--manifest", str(ROOT / "examples" / name)]) == 0


def test_demo_signed_then_bundle_tools(tmp_path, keyfile, capsys):
    out = tmp_path / "run"
    assert main(["demo", "--out", str(out), "--sign-key-file", str(keyfile)]) == 0
    text = capsys.readouterr().out
    assert "G07 pass" in text and "signature valid" in text
    bundle = out / "bundle"
    assert main(["bundle", "verify", "--bundle", str(bundle), "--key-file", str(keyfile)]) == 0
    assert json.loads(capsys.readouterr().out)["signature"] == "valid"
    zp = tmp_path / "ev.zip"
    assert main(["bundle", "export", "--bundle", str(bundle), "--zip", str(zp)]) == 0
    capsys.readouterr()
    assert main(["bundle", "import", "--zip", str(zp), "--dest", str(tmp_path / "imp"), "--key-file", str(keyfile)]) == 0
    assert main(["report", "--bundle", str(tmp_path / "imp"), "--key-file", str(keyfile)]) == 0


def test_bundle_verify_fails_on_tamper(tmp_path, demo_run, capsys):
    b = tmp_path / "b"
    shutil.copytree(demo_run["bundle"], b)
    (b / "journal.ndjson").write_text("{}\n")
    assert main(["bundle", "verify", "--bundle", str(b)]) == 1


def test_bundle_import_rejects_bad_zip(tmp_path, capsys):
    (tmp_path / "x.zip").write_bytes(b"nope")
    assert main(["bundle", "import", "--zip", str(tmp_path / "x.zip"), "--dest", str(tmp_path / "d")]) == 2
    assert "bundle rejected" in capsys.readouterr().err


def test_short_signing_key_refused(tmp_path):
    k = tmp_path / "short.key"
    k.write_bytes(b"short")
    with pytest.raises(SystemExit):
        main(["demo", "--out", str(tmp_path / "x"), "--sign-key-file", str(k)])


def test_demo_on_dynamodb_fake(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path / "run"), "--store", "dynamodb-fake"]) == 0
    assert "store backend: dynamodb-fake" in capsys.readouterr().out


def test_trials_command(tmp_path, capsys):
    assert main(["trials", "--count", "2", "--seed", "3", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "trials.json").is_file() and "Summary" in capsys.readouterr().out


def test_bench_command(tmp_path):
    assert main(["bench", "--days", "0.02", "--rates", "5", "--seconds", "0.3", "--out", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "bench.json").read_text())["levels"][0]["errors"] == 0


def test_iac_check_command(capsys):
    assert main(["iac", "check", "--dir", str(ROOT / "infra")]) == 0
    assert "OK" in capsys.readouterr().out


def test_iac_check_fails_on_bad_dir(tmp_path):
    (tmp_path / "x.tf").write_text('resource "aws_route53_zone" "z" {\n}\n')
    assert main(["iac", "check", "--dir", str(tmp_path)]) == 1


def test_aws_commands_offline(tmp_path, capsys):
    m = str(ROOT / "examples" / "aws-lab.example.json")
    assert main(["aws", "preflight", "--manifest", m]) == 1  # account cannot be confirmed offline
    assert main(["aws", "tfvars", "--manifest", m, "--out", str(tmp_path / "v.json")]) == 0
    assert json.loads((tmp_path / "v.json").read_text())["primary_region"] == "us-east-1"
    assert main(["aws", "estimate", "--manifest", m, "--prices", str(ROOT / "examples" / "aws-prices.example.json")]) == 0
    assert "unknown (missing prices)" in capsys.readouterr().out


def test_aws_tfvars_to_stdout(capsys):
    assert main(["aws", "tfvars", "--manifest", str(ROOT / "examples" / "aws-lab.example.json")]) == 0
    assert json.loads(capsys.readouterr().out)["secondary_region"] == "us-west-2"


@pytest.mark.parametrize("argv", [["experiment", "run", "--scenario", "nope", "--region", "region-a"],
                                  ["demo", "--store", "postgres"], ["bundle"], ["aws"]])
def test_bad_arguments_exit_2(argv):
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 2


def test_writer_halt_is_a_cli_scenario():
    args = build_parser().parse_args(["experiment", "run", "--scenario", "writer-halt", "--region", "region-a",
                                      "--duration", "60"])
    assert args.scenario == "writer-halt"

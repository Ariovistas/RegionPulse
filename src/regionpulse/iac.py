"""Static policy checks for the Terraform in infra/ (plan T17A, gate G10's local part).

A small, dependency-free reader: it finds top-level blocks and their bodies by brace matching and
applies the lab's rules. It is a guard rail for this repository's own files, not a general HCL parser;
``terraform validate`` (run in CI) and a human review of ``terraform plan`` are still required.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .aws.plan import APPROVED_REGIONS

BLOCK_RE = re.compile(r'^(resource|data|provider|module)\s+"([^"]+)"(?:\s+"([^"]+)")?\s*\{', re.M)
REGION_LITERAL_RE = re.compile(r'\bregion(?:_name)?\s*=\s*"([a-z]{2}-[a-z]+-\d)"')
ACTIONS_RE = re.compile(r'actions\s*=\s*\[([^\]]*)\]', re.S)
RESOURCES_RE = re.compile(r'resources\s*=\s*\[([^\]]*)\]', re.S)
WRITE_VERBS = ("Put", "Delete", "Update", "BatchWrite", "Create", "Attach", "Tag")
SECRET_RES = [re.compile(r"A[KS]IA[0-9A-Z]{16}"), re.compile(r"aws_secret_access_key", re.I),
              re.compile(r'\b(password|secret)\s*=\s*"[^"]+"', re.I)]


@dataclass
class Block:
    kind: str
    type: str
    name: str
    body: str
    file: str
    line: int


def _body(text: str, open_idx: int) -> str:
    depth, i, in_str = 0, open_idx, False
    while i < len(text):
        c = text[i]
        if c == '"' and text[i - 1] != "\\":
            in_str = not in_str
        elif not in_str:
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return text[open_idx + 1:i]
        i += 1
    raise ValueError("unbalanced braces")


def parse_blocks(text: str, file: str = "<text>") -> list[Block]:
    blocks = []
    for m in BLOCK_RE.finditer(text):
        kind, t, n = m.group(1), m.group(2), m.group(3) or ""
        blocks.append(Block(kind, t, n, _body(text, m.end() - 1), file, text.count("\n", 0, m.start()) + 1))
    return blocks


def _strip_comments(text: str) -> str:
    return re.sub(r"(?m)^\s*(#|//).*$", "", text)


def check_texts(files: dict[str, str]) -> dict:
    findings: list[dict[str, str]] = []

    def fail(rule: str, where: str, msg: str) -> None:
        findings.append({"rule": rule, "where": where, "message": msg})

    blocks: list[Block] = []
    for name, raw in sorted(files.items()):
        text = _strip_comments(raw)
        blocks += parse_blocks(text, name)
        for rx in SECRET_RES:
            if rx.search(text):
                fail("P08", name, "something that looks like a credential is written in the configuration")
        for m in REGION_LITERAL_RE.finditer(text):
            if m.group(1) not in APPROVED_REGIONS:
                fail("P04", name, f"region {m.group(1)} is not on the approved list")
        if re.search(r'acl\s*=\s*"public-read(-write)?"', text):
            fail("P02", name, "a bucket ACL makes objects public")

    resources = [b for b in blocks if b.kind == "resource"]
    where = lambda b: f"{b.file}:{b.line} {b.type}.{b.name}"  # noqa: E731

    for b in resources:
        if b.type in ("aws_route53_zone", "aws_route53domains_registered_domain"):
            fail("P01", where(b), "the hosted zone is operator-owned: look it up with a data source, never create it")
    buckets = [b for b in resources if b.type == "aws_s3_bucket"]
    pabs = [b for b in resources if b.type == "aws_s3_bucket_public_access_block"]
    for bkt in buckets:
        ref = f"aws_s3_bucket.{bkt.name}.id"
        pab = next((p for p in pabs if ref in p.body), None)
        if pab is None:
            fail("P02", where(bkt), "bucket has no public access block")
            continue
        for flag in ("block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"):
            if not re.search(rf"{flag}\s*=\s*true", pab.body):
                fail("P02", where(pab), f"{flag} is not true")

    policy_docs = [b for b in blocks if b.kind == "data" and b.type == "aws_iam_policy_document"]
    for doc in policy_docs:
        for stmt in re.split(r"\bstatement\s*\{", doc.body)[1:]:
            acts = [a.strip().strip('"') for a in (ACTIONS_RE.search(stmt).group(1).split(",") if ACTIONS_RE.search(stmt) else [])
                    if a.strip()]
            res_m = RESOURCES_RE.search(stmt)
            res = [r.strip().strip('"') for r in res_m.group(1).split(",")] if res_m else []
            if "effect" in stmt and re.search(r'effect\s*=\s*"Deny"', stmt):
                continue
            for a in acts:
                if a == "*" or a.endswith(":*"):
                    fail("P03", f"{doc.file}:{doc.line} {doc.name}", f"wildcard action {a}")
            writes = [a for a in acts if any(a.split(":")[-1].startswith(v) for v in WRITE_VERBS)]
            if writes and ("*" in res or not res) and "sts:AssumeRole" not in acts:
                fail("P03", f"{doc.file}:{doc.line} {doc.name}", f"write actions {writes} on every resource")
    for b in resources:
        if b.type in ("aws_iam_policy", "aws_iam_role_policy") and re.search(r'"Action"\s*:\s*"\*"', b.body):
            fail("P03", where(b), "inline policy allows every action")

    if not any(b.type == "aws_budgets_budget" for b in resources):
        fail("P05", "infra", "no budget alarm (aws_budgets_budget) is defined")

    providers = [b for b in blocks if b.kind == "provider" and b.type == "aws"]
    if not providers:
        fail("P06", "infra", "no aws provider block found")
    for p in providers:
        if "allowed_account_ids" not in p.body:
            fail("P06", f"{p.file}:{p.line} provider", "provider does not pin allowed_account_ids")
        if "default_tags" not in p.body:
            fail("P06", f"{p.file}:{p.line} provider", "provider does not set default_tags")

    for t in (b for b in resources if b.type == "aws_dynamodb_table" and "replica" in b.body):
        if "prevent_destroy = true" not in re.sub(r"\s+", " ", t.body):
            fail("P07", where(t), "global table is not protected with prevent_destroy")
        if not re.search(r"point_in_time_recovery\s*\{\s*enabled\s*=\s*true", t.body):
            fail("P07", where(t), "point-in-time recovery is not enabled (needed for restore)")

    rules = {"P01": "no hosted zone created or deleted", "P02": "no public S3 buckets",
             "P03": "least-privilege IAM (no wildcard writes)", "P04": "approved regions only",
             "P05": "budget alarm defined", "P06": "account pinned and tags on every provider",
             "P07": "events table protected and restorable", "P08": "no credentials in the configuration"}
    failed = {f["rule"] for f in findings}
    return {"ok": not findings, "files": sorted(files), "blocks": len(blocks), "findings": findings,
            "rules": [{"rule": r, "what": w, "result": "fail" if r in failed else "pass"} for r, w in rules.items()]}


def check_dir(path: str | Path) -> dict:
    root = Path(path)
    files = {str(p.relative_to(root)): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.tf"))}
    if not files:
        raise FileNotFoundError(str(root / "*.tf"))
    return check_texts(files)

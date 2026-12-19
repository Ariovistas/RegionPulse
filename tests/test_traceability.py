"""docs/traceability.md names real tests and covers every plan test T01A-T18C."""

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
DOC = (ROOT / "docs" / "traceability.md").read_text(encoding="utf-8")
ROWS = [line for line in DOC.splitlines() if re.match(r"\| T\d\d[ABC] ", line)]


def test_every_plan_test_has_a_row():
    ids = [row.split("|")[1].strip() for row in ROWS]
    expected = [f"T{n:02d}{s}" for n in range(1, 19) for s in "ABC"]
    assert ids == expected


def test_statuses_are_from_the_fixed_set():
    for row in ROWS:
        assert row.split("|")[3].strip() in {"local", "partial", "needs AWS"}, row


def test_totals_line_matches_rows():
    counts = {k: sum(1 for r in ROWS if r.split("|")[3].strip() == k) for k in ("local", "partial", "needs AWS")}
    assert f"Totals: {counts['local']} local, {counts['partial']} partial, {counts['needs AWS']} need AWS." in DOC


def test_named_tests_exist():
    refs = re.findall(r"`(test_[a-z0-9_]+\.py)::(test_[a-z0-9_]+)`", DOC)
    assert len(refs) > 60
    for file, name in refs:
        source = (ROOT / "tests" / file).read_text(encoding="utf-8")
        assert re.search(rf"def {name}\(", source), f"{file}::{name}"


def test_named_js_tests_exist():
    for js in re.findall(r"`(tests/web/[a-z-]+\.test\.js)`", DOC):
        assert (ROOT / js).is_file(), js


def test_local_rows_name_at_least_one_test():
    for row in ROWS:
        if row.split("|")[3].strip() == "local":
            assert "::test_" in row or "By design" in row, row

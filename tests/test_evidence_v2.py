"""RP-C018 evidence bundles: keyed signatures, recomputation, CSV exports and portable archives (T18A-T18C)."""
import csv
import io
import json
import zipfile

import pytest
from conftest import TEST_KEY

from regionpulse.evidence import (
    EVIDENCE_SCHEMA,
    BundleError,
    compute_metrics,
    export_csv,
    export_zip,
    import_zip,
    sign_listing,
    summarise,
    verify_bundle,
    write_bundle,
)

RUN = {"run_id": "run-x", "profile": "local"}


def test_t18a_signed_demo_bundle_verifies(bundle_copy):
    res = verify_bundle(bundle_copy, TEST_KEY)
    assert res["ok"] and res["signature"] == "valid" and res["evidence_schema"] == EVIDENCE_SCHEMA
    assert res["provenance"].startswith("keyed")


def test_signature_present_but_unchecked_without_key(bundle_copy):
    res = verify_bundle(bundle_copy)
    assert res["ok"] and res["signature"].startswith("present, not checked")


def test_wrong_key_is_invalid(bundle_copy):
    res = verify_bundle(bundle_copy, b"another-test-key-not-real")
    assert not res["ok"] and res["signature"] == "INVALID"


def test_key_given_but_no_signature_is_a_problem(tmp_path):
    write_bundle(tmp_path, {"run.json": b"{}"}, RUN)
    res = verify_bundle(tmp_path, TEST_KEY)
    assert res["signature"] == "absent" and any("bundle.sig" in p for p in res["problems"])


def test_editing_listing_breaks_signature(bundle_copy):
    listing = json.loads((bundle_copy / "bundle.json").read_text())
    listing["run_id"] = "someone-else"
    (bundle_copy / "bundle.json").write_text(json.dumps(listing))
    assert verify_bundle(bundle_copy, TEST_KEY)["signature"] == "INVALID"


def test_t18a_tampered_file_detected(bundle_copy):
    (bundle_copy / "journal.ndjson").write_bytes(b'{"forged": true}\n')
    res = verify_bundle(bundle_copy, TEST_KEY)
    assert not res["ok"] and "journal.ndjson: hash mismatch" in res["problems"]


def test_missing_file_detected(bundle_copy):
    (bundle_copy / "metrics.json").unlink()
    assert "metrics.json: missing" in verify_bundle(bundle_copy)["problems"]


def test_unlisted_file_reported(bundle_copy):
    (bundle_copy / "extra.txt").write_text("x")
    assert verify_bundle(bundle_copy)["unlisted_files"] == ["extra.txt"]


def test_symlink_member_refused(bundle_copy):
    (bundle_copy / "run.json").unlink()
    (bundle_copy / "run.json").symlink_to("/etc/hostname")
    with pytest.raises(BundleError):
        verify_bundle(bundle_copy)


def test_missing_listing_raises(tmp_path):
    with pytest.raises(BundleError):
        verify_bundle(tmp_path)


def test_bad_json_listing_raises(tmp_path):
    (tmp_path / "bundle.json").write_text("{nope")
    with pytest.raises(BundleError):
        verify_bundle(tmp_path)


@pytest.mark.parametrize("name", ["../x.json", "sub/x.json", "bundle.json", "bundle.sig", ".hidden"])
def test_write_bundle_refuses_names(tmp_path, name):
    with pytest.raises(BundleError):
        write_bundle(tmp_path, {name: b"x"}, RUN)


def test_unsigned_rewrite_removes_stale_signature(tmp_path):
    write_bundle(tmp_path, {"run.json": b"{}"}, RUN, sign_key=TEST_KEY)
    assert (tmp_path / "bundle.sig").exists()
    write_bundle(tmp_path, {"run.json": b"{}"}, RUN)
    assert not (tmp_path / "bundle.sig").exists()


def test_sign_listing_shape():
    sig = sign_listing(b"abc", TEST_KEY)
    assert sig.startswith("hmac-sha256:") and len(sig) == len("hmac-sha256:") + 64
    assert sign_listing(b"abc", TEST_KEY) == sig != sign_listing(b"abd", TEST_KEY)


def test_t18c_metrics_recomputed_match_stored(bundle_copy):
    stored = json.loads((bundle_copy / "metrics.json").read_text())
    again = compute_metrics(bundle_copy)
    def key(r):
        return (r["experiment_id"], r["target"])

    assert sorted(summarise(again), key=key) == sorted(summarise(stored), key=key)


def test_recomputed_intervals_have_phases(bundle_copy):
    m = compute_metrics(bundle_copy)
    for e in m["experiments"]:
        for iv in e["intervals"].values():
            assert iv["phases"]["verdict"] in ("FINALIZED", "OPEN", "INCONCLUSIVE")
            if iv["outcome"] == "recovered":
                assert iv["lower_s"] < iv["upper_s"]


def test_latency_percentiles_present(bundle_copy):
    targets = compute_metrics(bundle_copy)["targets"]
    assert targets and all(v["latency_ms_p50"] is None or v["latency_ms_p50"] <= v["latency_ms_p95"]
                           for v in targets.values())


def test_csv_exports_carry_run_identity(bundle_copy):
    m = compute_metrics(bundle_copy)
    out = export_csv(m, {"run_id": "r1", "config_digest": "sha256:abc"})
    assert set(out) == {"availability.csv", "recovery.csv", "markers.csv"}
    for data in out.values():
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        assert rows and all(r["run_id"] == "r1" and r["config_digest"] == "sha256:abc" for r in rows)


@pytest.mark.parametrize("cell", ["=HYPERLINK(1)", "+1", "-2", "@SUM(A1)", "\tx"])
def test_csv_injection_neutralised(cell):
    m = {"targets": {cell: {"N": 1, "S": 1, "F": 0, "U": 0, "observed": 1, "lower_bound": 1, "data_fresh_ratio": 1,
                            "latency_ms_p50": 1, "latency_ms_p95": 1}},
         "experiments": [], "rpo_checks": []}
    data = export_csv(m, {"run_id": "r"})["availability.csv"].decode()
    assert f",'{cell}" in data or f",\"'{cell}" in data


def test_demo_csv_matches_bundle(bundle_copy):
    rows = list(csv.DictReader(io.StringIO((bundle_copy / "recovery.csv").read_text())))
    scenarios = {r["scenario"] for r in rows}
    assert {"single-api", "replication-pause", "writer-halt"} <= scenarios


def test_t18b_zip_round_trip(bundle_copy, tmp_path):
    zp = export_zip(bundle_copy, tmp_path / "out" / "ev.zip")
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        assert all(n.startswith("demo-run-001/") for n in names) and "demo-run-001/bundle.sig" in names
    res = import_zip(zp, tmp_path / "imported", TEST_KEY)
    assert res["ok"] and res["signature"] == "valid"


def test_zip_export_is_deterministic(bundle_copy, tmp_path):
    a = export_zip(bundle_copy, tmp_path / "a.zip").read_bytes()
    b = export_zip(bundle_copy, tmp_path / "b.zip").read_bytes()
    assert a == b


def test_export_refuses_broken_bundle(bundle_copy, tmp_path):
    (bundle_copy / "run.json").write_text("{}")
    with pytest.raises(BundleError):
        export_zip(bundle_copy, tmp_path / "x.zip")


def _zip(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return path


@pytest.mark.parametrize("bad", ["/abs/run.json", "r/../run.json", "r\\run.json", "C:/r/run.json",
                                 "run.json", "r/sub/run.json", "r/.hidden"])
def test_t18b_import_rejects_unsafe_members(tmp_path, bad):
    zp = _zip(tmp_path / "bad.zip", {bad: b"{}"})
    with pytest.raises(BundleError):
        import_zip(zp, tmp_path / "dest")
    assert not (tmp_path / "dest").exists()


def test_import_rejects_two_roots(tmp_path):
    zp = _zip(tmp_path / "two.zip", {"a/run.json": b"{}", "b/run.json": b"{}"})
    with pytest.raises(BundleError):
        import_zip(zp, tmp_path / "dest")


def test_import_rejects_symlink_member(tmp_path):
    zp = tmp_path / "sym.zip"
    with zipfile.ZipFile(zp, "w") as z:
        info = zipfile.ZipInfo("r/run.json")
        info.external_attr = 0o120777 << 16
        z.writestr(info, "/etc/passwd")
    with pytest.raises(BundleError):
        import_zip(zp, tmp_path / "dest")


def test_import_rejects_non_zip_and_empty(tmp_path):
    (tmp_path / "x.zip").write_bytes(b"not a zip")
    with pytest.raises(BundleError):
        import_zip(tmp_path / "x.zip", tmp_path / "d1")
    with pytest.raises(BundleError):
        import_zip(_zip(tmp_path / "e.zip", {}), tmp_path / "d2")


def test_import_refuses_non_empty_destination(bundle_copy, tmp_path):
    zp = export_zip(bundle_copy, tmp_path / "ev.zip")
    (tmp_path / "dest").mkdir()
    (tmp_path / "dest" / "keep.txt").write_text("mine")
    with pytest.raises(BundleError):
        import_zip(zp, tmp_path / "dest")
    assert (tmp_path / "dest" / "keep.txt").read_text() == "mine"


def test_import_of_tampered_archive_reports_problem(bundle_copy, tmp_path):
    zp = export_zip(bundle_copy, tmp_path / "ev.zip")
    tampered = tmp_path / "t.zip"
    with zipfile.ZipFile(zp) as src, zipfile.ZipFile(tampered, "w") as dst:
        for m in src.infolist():
            data = src.read(m)
            if m.filename.endswith("journal.ndjson"):
                data = data + b'{"forged": 1}\n'
            dst.writestr(m.filename, data)
    res = import_zip(tampered, tmp_path / "dest", TEST_KEY)
    assert not res["ok"] and any("journal.ndjson" in p for p in res["problems"])

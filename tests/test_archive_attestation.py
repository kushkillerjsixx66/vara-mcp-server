"""Archive attestation — audit 2026-12-04, finding V2-04 (D-16).

The index entry for a persisted scan carries a sha256 attestation of the
exact bytes written; verify_durable_scan re-checks retrievability and
integrity against it. Legacy entries (no attestation) must report
"no_attestation", never an assumed pass.
"""
from __future__ import annotations

import json

import pytest

from src import durable


@pytest.fixture()
def local_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "local")
    monkeypatch.setenv("VARA_LOCAL_ARCHIVE_ROOT", str(tmp_path / "archive"))
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return tmp_path


REPORT = {
    "scan_id": "abcd1234-0000-0000-0000-000000000000",
    "scan_label": "attestation",
    "timestamp": "2026-12-04T12:00:00",
    "signals": [{"signal_id": "s1"}],
}


def _index_path(root):
    return next(root.rglob("index.json"))


def _scan_file(root):
    return next(root.rglob("scan_*.json"))


def test_persist_attests_and_verifies(local_backend):
    status = durable.persist_scan_report(dict(REPORT))
    assert status["persisted"] is True
    assert status["attested"] is True
    att = status["attestation"]
    assert att["backend"] == "local"
    assert len(att["sha256"]) == 64

    entry = durable.load_index()[0]
    assert entry["attestation"]["sha256"] == att["sha256"]

    result = durable.verify_durable_scan(REPORT["scan_id"])
    assert result["verification"] == "verified"
    assert result["actual_sha256"] == att["sha256"]


def test_verify_detects_tampering(local_backend):
    durable.persist_scan_report(dict(REPORT))
    scan_file = _scan_file(local_backend)
    body = json.loads(scan_file.read_text())
    body["scan_label"] = "tampered"
    scan_file.write_text(json.dumps(body, indent=2))
    result = durable.verify_durable_scan(REPORT["scan_id"])
    assert result["verification"] == "hash_mismatch"


def test_legacy_entry_reports_no_attestation(local_backend):
    durable.persist_scan_report(dict(REPORT))
    index_file = _index_path(local_backend)
    entries = json.loads(index_file.read_text())
    for e in entries:
        e.pop("attestation", None)
    index_file.write_text(json.dumps(entries, indent=2))
    result = durable.verify_durable_scan(REPORT["scan_id"])
    assert result["verification"] == "no_attestation"


def test_unknown_scan_is_not_found(local_backend):
    durable.persist_scan_report(dict(REPORT))
    result = durable.verify_durable_scan("ffffffff-0000-0000-0000-000000000000")
    assert result["verification"] == "not_found"

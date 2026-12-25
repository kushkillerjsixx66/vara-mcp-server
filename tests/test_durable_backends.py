"""Defect B — durable storage verification.

Local/filesystem fallback round-trip (scan archive AND Veil hold state),
backend selection, and Vercel Blob request shaping against a fake Blob API
(no real store, no credentials).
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


def test_local_fallback_round_trip_scan_and_state(local_backend, monkeypatch):
    # Data root (hot cache) is separate from the archive root.
    from src import config

    monkeypatch.setattr(config, "VARA_DATA_ROOT", local_backend / "data", raising=False)
    monkeypatch.setattr(config, "OUTPUT_DIR", local_backend / "data" / "vara_output", raising=False)
    monkeypatch.setattr(config, "VEIL_HOLD_PATH", local_backend / "data" / "veil_hold.json", raising=False)
    monkeypatch.setattr(config, "VAULT_SIGNALS_PATH", local_backend / "data" / "vault_signals.json", raising=False)
    monkeypatch.setattr(config, "VEIL_TRAJECTORIES_PATH", local_backend / "data" / "veil_trajectories.json", raising=False)
    monkeypatch.setattr(config, "DRIFT_LOG_PATH", local_backend / "data" / "vara_drift_log.json", raising=False)
    config.ensure_writable_data_root()

    assert durable.backend_name() == "local"
    assert durable.enabled() is True

    report = {
        "scan_id": "abcd1234-0000-0000-0000-000000000000",
        "scan_label": "roundtrip",
        "timestamp": "2026-10-10T12:00:00",
        "signals": [{"signal_id": "s1"}],
        "all_signals": [{"signal_id": "s1"}, {"signal_id": "s2", "disposition": "pruned"}],
    }
    status = durable.persist_scan_report(report)
    assert status["persisted"] is True
    assert status["backend"] == "local"
    assert status["index_updated"] is True

    # Veil hold state is mirrored too, not just the scan archive.
    (local_backend / "data" / "veil_hold.json").write_text(json.dumps({"s9": {"status": "HELD"}}))
    state_status = durable.persist_state_files()
    assert state_status["files"]["veil_hold.json"] == "ok"

    # Reads come back from the archive, not the hot cache.
    fetched = durable.fetch_durable_scan("abcd1234")
    assert fetched is not None and fetched["scan_label"] == "roundtrip"
    listed = durable.list_durable_scans()
    assert listed and listed[0]["scan_id"] == report["scan_id"]
    assert listed[0]["all_signal_count"] == 2

    # Hydration restores state + scan files into a fresh data root.
    (local_backend / "data" / "veil_hold.json").unlink()
    result = durable.hydrate_from_durable()
    assert result["hydrated_state"] >= 1
    assert (local_backend / "data" / "veil_hold.json").exists()


def test_backend_selection(monkeypatch):
    monkeypatch.delenv("VARA_DURABLE_BACKEND", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "blob-token")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-token")
    assert durable.backend_name() == "blob"  # Blob preferred when both present

    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN")
    assert durable.backend_name() == "github"

    monkeypatch.delenv("GITHUB_TOKEN")
    assert durable.backend_name() == "local"  # off-serverless fallback

    monkeypatch.setenv("VERCEL", "1")
    assert durable.backend_name() == "none"  # serverless without credentials: honest none
    assert durable.enabled() is False

    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "blob-token")
    assert durable.backend_name() == "blob" and durable.enabled() is True


def test_blob_backend_round_trip_against_fake_api(monkeypatch):
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")

    store: dict[str, str] = {}
    calls: list[tuple[str, str]] = []

    def fake_http(method, url, *, headers=None, params=None, json_body=None, content=None, timeout=60.0):
        calls.append((method, url))
        assert (headers or {}).get("Authorization") == "Bearer test-token"
        if method == "PUT":
            path = url.split("blob.vercel-storage.com/", 1)[1]
            store[path] = content.decode("utf-8")
            return 200, json.dumps({"url": f"https://store.example/{path}", "pathname": path}).encode()
        if method == "GET" and url.endswith("blob.vercel-storage.com/"):
            prefix = (params or {}).get("prefix", "")
            blobs = [
                {"pathname": p, "url": f"https://store.example/{p}",
                 "downloadUrl": f"https://store.example/{p}?download=1"}
                for p in store if p.startswith(prefix)
            ]
            return 200, json.dumps({"blobs": blobs, "hasMore": False}).encode()
        if method == "GET" and url.startswith("https://store.example/"):
            path = url.split("store.example/", 1)[1].split("?")[0]
            if path in store:
                return 200, store[path].encode()
            return 404, b""
        return 500, b""

    monkeypatch.setattr(durable, "_http_request", fake_http)

    report = {"scan_id": "beef5678-0000-0000-0000-000000000000", "scan_label": "blobtest",
              "timestamp": "2026-10-10T12:00:00", "signals": []}
    status = durable.persist_scan_report(report)
    assert status["persisted"] is True and status["backend"] == "blob"
    assert any(p.startswith("data/archive/scans/") for p in store)
    assert "data/archive/index.json" in store

    fetched = durable.fetch_durable_scan("beef5678")
    assert fetched is not None and fetched["scan_label"] == "blobtest"



def test_warm_hydration_merges_all_existing_state_files(monkeypatch, tmp_path):
    """A warm instance must see durable-only state before serving read tools."""
    from src import config

    data_root = tmp_path / "data"
    data_root.mkdir()
    paths = {
        "vault_signals.json": data_root / "vault_signals.json",
        "veil_hold.json": data_root / "veil_hold.json",
        "veil_trajectories.json": data_root / "veil_trajectories.json",
        "vara_drift_log.json": data_root / "vara_drift_log.json",
    }
    local_state = {
        "vault_signals.json": [{"vault_id": "local-vault"}],
        "veil_hold.json": {},
        "veil_trajectories.json": {"local-signal": {"score": 0.2}},
        "vara_drift_log.json": [
            {"scan_id": "local-scan", "source_id": "local-source", "plane": "tech"}
        ],
    }
    remote_state = {
        "vault_signals.json": [{"vault_id": "remote-vault"}],
        "veil_hold.json": {},
        "veil_trajectories.json": {"remote-signal": {"score": 0.8}},
        "vara_drift_log.json": [
            {"scan_id": "remote-scan", "source_id": "remote-source", "plane": "science"}
        ],
    }
    for name, path in paths.items():
        path.write_text(json.dumps(local_state[name]), encoding="utf-8")

    monkeypatch.setattr(config, "VARA_DATA_ROOT", data_root)
    monkeypatch.setattr(config, "OUTPUT_DIR", data_root / "vara_output")
    monkeypatch.setattr(durable, "enabled", lambda: True)
    monkeypatch.setattr(durable, "_backend", lambda: "test")
    monkeypatch.setattr(
        durable,
        "_store_get_text",
        lambda path: json.dumps(remote_state[path.rsplit("/", 1)[-1]])
        if path.rsplit("/", 1)[-1] in remote_state else None,
    )
    monkeypatch.setattr(config, "ensure_writable_data_root", lambda: None)
    monkeypatch.setattr(durable, "load_index", lambda: [])

    result = durable.hydrate_from_durable()

    assert result["hydrated_state"] == 3
    assert {entry["vault_id"] for entry in json.loads(paths["vault_signals.json"].read_text())} == {
        "local-vault", "remote-vault"
    }
    assert set(json.loads(paths["veil_trajectories.json"].read_text())) == {
        "local-signal", "remote-signal"
    }
    drift = json.loads(paths["vara_drift_log.json"].read_text())
    assert {entry["scan_id"] for entry in drift} == {"local-scan", "remote-scan"}



def test_blob_state_cas_retries_and_merges_competing_create(monkeypatch):
    """A losing first writer re-reads, merges, and conditionally commits."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.setenv("VARA_BLOB_ACCESS", "private")
    path = durable._state_path("vault_signals.json")
    store: dict[str, str] = {}
    etags: dict[str, str] = {}
    writes = 0
    reads = []

    def fake_http(method, url, *, headers=None, params=None, json_body=None,
                  content=None, timeout=60.0):
        nonlocal writes
        headers = headers or {}
        assert headers.get("Authorization") == "Bearer test-token"
        if method == "GET" and url.endswith("blob.vercel-storage.com/"):
            prefix = (params or {}).get("prefix", "")
            blobs = [
                {
                    "pathname": key,
                    "etag": etags[key],
                    "downloadUrl": f"https://store.example/{key}?download=1",
                }
                for key in store if key.startswith(prefix)
            ]
            return 200, json.dumps({"blobs": blobs, "hasMore": False}).encode()
        if method == "GET" and url.startswith("https://store.example/"):
            reads.append(url)
            assert "cache=0" in url
            key = url.split("store.example/", 1)[1].split("?", 1)[0]
            return 200, store[key].encode()
        if method == "PUT":
            writes += 1
            assert headers.get("x-vercel-blob-access") == "private"
            if writes == 1:
                # Simulate another instance winning the create-only race.
                store[path] = json.dumps([{"vault_id": "remote-writer"}])
                etags[path] = '"etag-remote"'
                assert headers.get("x-allow-overwrite") == "0"
                return 409, b""
            if headers.get("x-if-match") != etags.get(path):
                return 412, b""
            store[path] = content.decode("utf-8")
            etags[path] = '"etag-local"'
            return 200, b"{}"
        return 500, b""

    monkeypatch.setattr(durable, "_http_request", fake_http)
    local = json.dumps([{"vault_id": "local-writer"}])

    ok, outcome = durable._blob_merge_put_state("vault_signals.json", local)

    assert ok is True and outcome == "ok"
    saved = json.loads(store[path])
    assert {item["vault_id"] for item in saved} == {
        "local-writer", "remote-writer"
    }
    assert writes == 2
    assert reads and all("cache=0" in url for url in reads)


def test_blob_state_cas_reports_exhausted_conflicts(monkeypatch):
    """Repeated ETag conflicts fail honestly instead of claiming persistence."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.setenv("VARA_BLOB_ACCESS", "private")
    reads = []
    writes = []

    def fake_read(path):
        reads.append(path)
        return '[{"vault_id":"remote"}]', '"etag-stale"'

    def fake_put(path, content, etag):
        writes.append((path, content, etag))
        return 412

    monkeypatch.setattr(durable, "_blob_get_text_with_etag", fake_read)
    monkeypatch.setattr(durable, "_blob_put_text_conditional", fake_put)

    ok, outcome = durable._blob_merge_put_state(
        "vault_signals.json", '[{"vault_id":"local"}]', retries=3,
    )

    assert ok is False
    assert outcome == "conflict_retry_exhausted"
    assert len(reads) == 3
    assert len(writes) == 3



def _public_store_fakes(monkeypatch, store, on_put=None):
    """In-memory blob store behind the plain get/put pair (public path)."""
    def fake_get(path):
        return store.get(path)

    def fake_put(path, content):
        store[path] = content
        if on_put is not None:
            on_put(path, content)
        return True

    monkeypatch.setattr(durable, "_blob_get_text", fake_get)
    monkeypatch.setattr(durable, "_blob_put_text", fake_put)
    monkeypatch.setattr(durable.time, "sleep", lambda s: None)


def test_blob_state_public_reconcile_keeps_tombstones(monkeypatch):
    """Route 1 (2026-11-30): on a public store the state write reconciles
    instead of refusing — a stale local HELD copy cannot resurrect a
    lifecycle the remote already tombstoned, and new local state lands."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    path = durable._state_path("veil_hold.json")
    tombstone = {
        "signal_id": "sig:x", "lifecycle_id": "legacy:s1",
        "first_seen_scan": "s1", "status": "EXPIRED", "observations": [],
    }
    store = {path: json.dumps({"__terminal__:sig:x:legacy:s1": tombstone})}
    _public_store_fakes(monkeypatch, store)
    local = json.dumps({
        "sig:x": {**tombstone, "status": "HELD"},
        "sig:y": {
            "signal_id": "sig:y", "lifecycle_id": "legacy:s2",
            "first_seen_scan": "s2", "status": "HELD", "observations": [],
        },
    })

    ok, outcome = durable._blob_merge_put_state("veil_hold.json", local)

    assert ok is True and outcome == "ok"
    saved = json.loads(store[path])
    assert saved["__terminal__:sig:x:legacy:s1"]["status"] == "EXPIRED"
    assert "sig:x" not in saved
    assert saved["sig:y"]["status"] == "HELD"


def test_blob_state_public_reconcile_keeps_governed_restore(monkeypatch):
    """Live Dec 25: the restore returned 171/43 while the persist wrote
    back the old state — the merge's terminal-suppression pass deleted
    every restored entry whose identity matched a tombstone the remote
    still had. A governed restore survives and supersedes its tombstone;
    a stale copy with neither signal is still suppressed."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    path = durable._state_path("veil_hold.json")

    def tomb(sid, at):
        return {
            "signal_id": sid, "lifecycle_id": "legacy:s1",
            "first_seen_scan": "s1", "status": "EXPIRED",
            "observations": [{"scan_id": "s1", "event": "held"}],
            "updated_at": at,
        }

    store = {path: json.dumps({
        "__terminal__:sig:r:legacy:s1": tomb("sig:r", "2026-12-18T11:21:00"),
        "__terminal__:sig:n:legacy:s1": tomb("sig:n", "2026-12-18T11:21:00"),
        "__terminal__:sig:s:legacy:s1": tomb("sig:s", "2026-12-18T11:21:00"),
    })}
    _public_store_fakes(monkeypatch, store)
    local = json.dumps({
        # Governed restore: "restored" observation + newer updated_at.
        "sig:r": {"signal_id": "sig:r", "lifecycle_id": "legacy:s1",
                  "first_seen_scan": "s1", "status": "HELD", "missed_scans": 0,
                  "observations": [{"scan_id": "s1", "event": "held"},
                                   {"scan_id": "", "event": "restored"}],
                  "updated_at": "2026-12-25T21:55:00"},
        # Newer active copy, no "restored" event: survives on recency.
        "sig:n": {"signal_id": "sig:n", "lifecycle_id": "legacy:s1",
                  "first_seen_scan": "s1", "status": "HELD", "missed_scans": 0,
                  "observations": [{"scan_id": "s1", "event": "held"}],
                  "updated_at": "2026-12-25T21:55:00"},
        # Stale copy: neither signal — still suppressed.
        "sig:s": {"signal_id": "sig:s", "lifecycle_id": "legacy:s1",
                  "first_seen_scan": "s1", "status": "HELD",
                  "observations": [{"scan_id": "s1", "event": "held"}]},
    })

    ok, outcome = durable._blob_merge_put_state("veil_hold.json", local)

    assert ok is True and outcome == "ok"
    saved = json.loads(store[path])
    assert saved["sig:r"]["status"] == "HELD"
    assert saved["sig:r"]["missed_scans"] == 0
    assert "__terminal__:sig:r:legacy:s1" not in saved
    assert saved["sig:n"]["status"] == "HELD"
    assert "__terminal__:sig:n:legacy:s1" not in saved
    assert "sig:s" not in saved
    assert saved["__terminal__:sig:s:legacy:s1"]["status"] == "EXPIRED"


def test_blob_state_public_reconcile_folds_concurrent_writer(monkeypatch):
    """A writer landing between our put and the verification re-read is
    folded into the union on the next reconcile round, not clobbered."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    path = durable._state_path("vault_signals.json")
    store = {path: json.dumps([{"vault_id": "remote-1"}])}
    landed = {"done": False}

    def inject_competitor(p, content):
        if not landed["done"]:
            landed["done"] = True
            store[p] = json.dumps(
                json.loads(content) + [{"vault_id": "remote-2"}]
            )

    _public_store_fakes(monkeypatch, store, on_put=inject_competitor)

    ok, outcome = durable._blob_merge_put_state(
        "vault_signals.json", '[{"vault_id":"local"}]',
    )

    assert ok is True and outcome == "ok"
    saved = json.loads(store[path])
    assert {item["vault_id"] for item in saved} == {
        "local", "remote-1", "remote-2",
    }


def test_blob_put_access_header_matches_store_mode(monkeypatch):
    """Writes demand the access mode the connected store uses: public by
    default (the provisioned stores), private only when configured."""
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    seen = []

    def fake_http(method, url, *, headers=None, params=None, json_body=None,
                  content=None, timeout=60.0):
        seen.append((headers or {}).get("x-vercel-blob-access"))
        return 200, b"{}"

    monkeypatch.setattr(durable, "_http_request", fake_http)
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    assert durable._blob_put_text("data/x.json", "{}") is True
    monkeypatch.setenv("VARA_BLOB_ACCESS", "private")
    assert durable._blob_put_text("data/x.json", "{}") is True
    assert seen == ["public", "private"]


def test_blob_index_cas_retries_and_preserves_concurrent_scan(monkeypatch):
    """A stale ETag retry merges both scan-index writers without data loss."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.setenv("VARA_BLOB_ACCESS", "private")
    local = [{"scan_id": "local-scan", "timestamp": "2026-11-30T10:02:00Z"}]
    remote_versions = [
        ('[{"scan_id":"older-scan"}]', '"etag-1"'),
        ('[{"scan_id":"older-scan"},{"scan_id":"other-writer"}]', '"etag-2"'),
    ]
    reads = []
    writes = []

    def fake_read(path):
        reads.append(path)
        return remote_versions[min(len(reads) - 1, 1)]

    def fake_put(path, content, etag):
        writes.append((path, json.loads(content), etag))
        return 412 if len(writes) == 1 else 200

    monkeypatch.setattr(durable, "_blob_get_text_with_etag", fake_read)
    monkeypatch.setattr(durable, "_blob_put_text_conditional", fake_put)

    assert durable.save_index(local) is True
    assert len(reads) == 2
    assert len(writes) == 2
    saved = writes[-1][1]
    assert [item["scan_id"] for item in saved] == [
        "local-scan", "older-scan", "other-writer"
    ]
    assert writes[-1][2] == '"etag-2"'


def test_blob_index_public_reconcile_preserves_concurrent_scan(monkeypatch):
    """Route 1 (2026-11-30): on a public store the index write reconciles
    instead of refusing — local and remote entries both survive."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    path = durable._index_path()
    store = {path: json.dumps([{"scan_id": "older-scan"}])}
    _public_store_fakes(monkeypatch, store)

    assert durable.save_index([{"scan_id": "local-scan"}]) is True
    saved = json.loads(store[path])
    assert {item["scan_id"] for item in saved} == {"local-scan", "older-scan"}


def test_blob_state_public_reconcile_converges_despite_entry_order(monkeypatch):
    """Live evidence 2026-11-30: list-shaped state (the drift log)
    reported conflict_retry_exhausted while fully converged as a set —
    the merge emits entries in argument order, so string equality of
    the verification read never held. Reads that flip entry order must
    still read as converged."""
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "blob")
    monkeypatch.setenv("BLOB_READ_WRITE_TOKEN", "test-token")
    monkeypatch.delenv("VARA_BLOB_ACCESS", raising=False)
    path = durable._state_path("vara_drift_log.json")
    store = {path: json.dumps([{"scan_id": "s1", "source_id": "a"}])}

    def fake_get(p):
        raw = store.get(p)
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            return raw
        if isinstance(data, list):
            return json.dumps(list(reversed(data)))
        return raw

    def fake_put(p, content):
        store[p] = content
        return True

    monkeypatch.setattr(durable, "_blob_get_text", fake_get)
    monkeypatch.setattr(durable, "_blob_put_text", fake_put)
    monkeypatch.setattr(durable.time, "sleep", lambda s: None)

    ok, outcome = durable._blob_merge_put_state(
        "vara_drift_log.json", '[{"scan_id":"s2","source_id":"b"}]',
    )

    assert ok is True and outcome == "ok"
    saved = json.loads(store[path])
    assert {(e["scan_id"], e["source_id"]) for e in saved} == {
        ("s1", "a"), ("s2", "b"),
    }


# ─── Audit 2026-12-03: verified scan lookup ────────────────────────────────
# A prefix is a search key, never proof of identity. These tests pin the
# get_scan contract: exact wins, unique prefix resolves, ambiguity and
# unverifiable candidates never silently return the first match.

def _mk_report(scan_id):
    return {"scan_id": scan_id, "signals": [], "timestamp": "2026-12-03T00:00:00"}


def test_get_scan_ambiguous_prefix_is_an_error(tmp_path, monkeypatch):
    import json as _json
    from src import config, tools
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    for sid in ("abcd1234-aaaa", "abcd1234-bbbb"):
        (tmp_path / f"scan_{sid}.json").write_text(
            _json.dumps(_mk_report(sid)))
    result = tools.vara_get_scan({"scan_id": "abcd1234"})
    assert "error" in result and "Ambiguous" in result["error"]
    assert sorted(result["candidates"]) == ["abcd1234-aaaa", "abcd1234-bbbb"]


def test_get_scan_unique_prefix_resolves(tmp_path, monkeypatch):
    import json as _json
    from src import config, tools
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    (tmp_path / "scan_abcd1234.json").write_text(
        _json.dumps(_mk_report("abcd1234-aaaa")))
    result = tools.vara_get_scan({"scan_id": "abcd1234"})
    assert result.get("scan_id") == "abcd1234-aaaa"


def test_get_scan_exact_match_wins_over_prefix_sibling(tmp_path, monkeypatch):
    import json as _json
    from src import config, tools
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    for sid in ("abcd1234-aaaa", "abcd1234"):
        (tmp_path / f"scan_{sid}.json").write_text(
            _json.dumps(_mk_report(sid)))
    result = tools.vara_get_scan({"scan_id": "abcd1234"})
    assert result.get("scan_id") == "abcd1234"


# ─── F-05 / D-16 close-out ─────────────────────────────────────────────────
# GitHub Contents API returns no content for files over 1 MB
# (encoding "none"), which made every large durable scan unservable
# while the index still listed it. The blob fallback, the hydrate
# poison guard, and the persisted flag split are all exercised here
# against a fake GitHub API — no live network, no credentials.

import base64


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


@pytest.fixture()
def github_backend(tmp_path, monkeypatch):
    """GitHub backend against a fake Contents/Blob API.

    The index is small (base64 inline); the scan file is 2.7 MB of
    simulated report (Contents API returns encoding "none" for it, as
    GitHub does for files over 1 MB) and is only servable via the
    Git Blob API at its git_url.
    """
    from src import config

    report = {
        "scan_id": "d2b59d11-4379-479a-ba87-c36ff8c01830",
        "scan_label": "fir-030-cycle-2026-12-11",
        "timestamp": "2026-12-11T18:01:54.789952",
        "signals": [{"signal_id": "s1"}] * 10,
    }
    scan_body = json.dumps(report, indent=2)
    # Pad past the 1 MB Contents-API limit without changing the JSON.
    scan_body = scan_body[:-1] + " " * (2_700_000 - len(scan_body)) + "}"
    index = [{
        "scan_id": report["scan_id"],
        "scan_label": report["scan_label"],
        "timestamp": report["timestamp"],
        "config_hash": "8729d9490ee9f8b6",
        "active_planes": ["tech"],
        "signal_count": 10,
        "file": "scan_d2b59d11.json",
    }]
    state = {"blob_ok": True}
    monkeypatch.setenv("VARA_DURABLE_BACKEND", "github")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-test-token")
    monkeypatch.delenv("BLOB_READ_WRITE_TOKEN", raising=False)
    monkeypatch.setattr(config, "VARA_DATA_ROOT", tmp_path / "data", raising=False)
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path / "data" / "vara_output", raising=False)
    monkeypatch.setattr(config, "VEIL_HOLD_PATH", tmp_path / "data" / "veil_hold.json", raising=False)
    monkeypatch.setattr(config, "VAULT_SIGNALS_PATH", tmp_path / "data" / "vault_signals.json", raising=False)
    monkeypatch.setattr(config, "VEIL_TRAJECTORIES_PATH", tmp_path / "data" / "veil_trajectories.json", raising=False)
    monkeypatch.setattr(config, "DRIFT_LOG_PATH", tmp_path / "data" / "vara_drift_log.json", raising=False)
    config.ensure_writable_data_root()

    def fake_http(method, url, *, headers=None, params=None, json_body=None,
                  content=None, timeout=60.0):
        assert (headers or {}).get("Authorization") == "Bearer gh-test-token"
        if "/git/blobs/" in url:
            if not state["blob_ok"]:
                return 404, b""
            payload = {"content": _b64(scan_body), "encoding": "base64",
                       "size": len(scan_body)}
            return 200, json.dumps(payload).encode()
        if url.endswith("/contents/data/archive/index.json"):
            payload = {"content": _b64(json.dumps(index)), "encoding": "base64",
                       "size": len(json.dumps(index))}
            return 200, json.dumps(payload).encode()
        if url.endswith("/contents/data/archive/scans/scan_d2b59d11.json"):
            payload = {"content": "", "encoding": "none",
                       "size": len(scan_body),
                       "git_url": "https://api.github.com/repos/x/y/git/blobs/deadbeef"}
            return 200, json.dumps(payload).encode()
        return 404, b""

    monkeypatch.setattr(durable, "_http_request", fake_http)
    return {"report": report, "scan_body": scan_body, "index": index, "state": state}


def test_github_large_scan_served_via_blob_fallback(github_backend):
    """F-05 root cause: a >1 MB scan must resolve through the Blob API."""
    fetched = durable.fetch_durable_scan("d2b59d11")
    assert fetched is not None
    assert fetched["scan_id"] == github_backend["report"]["scan_id"]
    assert fetched["scan_label"] == "fir-030-cycle-2026-12-11"
    fetched_full = durable.fetch_durable_scan(
        "d2b59d11-4379-479a-ba87-c36ff8c01830")
    assert fetched_full is not None and fetched_full["scan_id"] == fetched["scan_id"]


def test_github_large_scan_blob_failure_returns_none_and_hydrates_nothing(
        github_backend, tmp_path):
    """When even the blob fallback fails, nothing is served and no empty
    file is written into the hot cache (the old code wrote '')."""
    from src import config

    github_backend["state"]["blob_ok"] = False
    assert durable.fetch_durable_scan("d2b59d11") is None
    result = durable.hydrate_from_durable()
    assert result["hydrated_scans"] == 0
    assert not (config.OUTPUT_DIR / "scan_d2b59d11.json").exists()


def test_cold_restore_list_get_serve_github_large_scan(github_backend):
    """Cold-instance restore proof: list -> get -> serve for a durable
    scan over 1 MB, from an empty data root."""
    from src import config

    result = durable.hydrate_from_durable()
    assert result["hydrated_scans"] == 1
    cached = config.OUTPUT_DIR / "scan_d2b59d11.json"
    assert cached.exists() and cached.stat().st_size > 1_000_000
    listed = durable.list_durable_scans()
    assert listed and listed[0]["scan_id"] == github_backend["report"]["scan_id"]
    fetched = durable.fetch_durable_scan("d2b59d11")
    assert fetched is not None and fetched["scan_label"] == "fir-030-cycle-2026-12-11"


def test_hydrate_overwrites_poisoned_empty_file(github_backend):
    """An empty scan file left by the pre-fix hydrate must be
    re-hydrated, not skipped because it exists."""
    from src import config

    poisoned = config.OUTPUT_DIR / "scan_d2b59d11.json"
    poisoned.write_text("", encoding="utf-8")
    result = durable.hydrate_from_durable()
    assert result["hydrated_scans"] == 1
    assert poisoned.stat().st_size > 1_000_000
    assert json.loads(poisoned.read_text())["scan_id"] == github_backend["report"]["scan_id"]


def test_persisted_requires_index_update(local_backend, monkeypatch):
    """F-05 flag split: persisted is True only when file AND index
    both succeed; an index failure is explicit, not silent."""
    report = {"scan_id": "feed1234-0000-0000-0000-000000000000",
              "scan_label": "persist-split", "timestamp": "2026-12-12T00:00:00",
              "signals": [{"signal_id": "s1"}]}
    monkeypatch.setattr(durable, "save_index", lambda entries: False)
    status = durable.persist_scan_report(report)
    assert status["persisted"] is False
    assert status["persisted_file"] is True
    assert status["index_updated"] is False
    assert "index" in (status.get("reason") or "")

    monkeypatch.setattr(durable, "save_index", lambda entries: True)
    monkeypatch.setattr(durable, "load_index", lambda: [report])
    status = durable.persist_scan_report(report)
    assert status["persisted"] is True
    assert status["persisted_file"] is True
    assert status["index_updated"] is True

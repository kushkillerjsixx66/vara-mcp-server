from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor" / "vara")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import vara_veil_vault as veil  # noqa: E402
from src import durable  # noqa: E402


def _signal():
    return {
        "signal_id": "sig:veil-test",
        "source_id": "src:veil-test",
        "observation_id": "obs:veil-test",
        "plane": "tech",
        "title": "Veil lifecycle test",
        "content": "A stable signal used to test recurrence.",
    }


def test_second_sighting_flags_review_due_and_stays_held_no_tombstone(
    monkeypatch, tmp_path
):
    """Evidence-only rule (operator ruling 2026-12-12): a second sighting
    flags the signal for governed review; it does NOT promote it, change
    its status, or move it to a tombstone. It stays HELD."""
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    first = veil.run_veil([_signal()], "scan-1")
    assert first.held_over == 1
    original = veil.load_veil_hold()["sig:veil-test"]
    original_lifecycle = original.lifecycle_id

    second = veil.run_veil([_signal()], "scan-2")
    assert second.promoted == 0
    assert second.promoted_signals == []
    assert len(second.review_due_signals) == 1
    assert second.review_due_signals[0]["signal_id"] == "sig:veil-test"
    stored = json.loads(state.read_text())
    assert not [k for k in stored if k.startswith("__terminal__:")]
    active = veil.load_veil_hold()["sig:veil-test"]
    assert active.status == "HELD"
    assert active.lifecycle_id == original_lifecycle
    assert active.review_due is True
    assert any(e["event"] == "review_due" for e in active.observations)

    third = veil.run_veil([_signal()], "scan-3")
    assert third.promoted == 0
    assert third.held_over == 1
    active = veil.load_veil_hold()["sig:veil-test"]
    assert active.status == "HELD"
    assert active.lifecycle_id == original_lifecycle


def test_expired_lifecycle_is_retained_as_tombstone(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1")
    veil.run_veil([], "scan-2")
    veil.run_veil([], "scan-3")
    report = veil.run_veil([], "scan-4")

    assert report.expired == 1
    stored = json.loads(state.read_text())
    terminal = [v for k, v in stored.items() if k.startswith("__terminal__:")]
    assert len(terminal) == 1
    assert terminal[0]["status"] == "EXPIRED"


def test_replaying_same_scan_does_not_increment_missed_count(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1")
    veil.run_veil([], "scan-2")
    veil.run_veil([], "scan-2")

    active = veil.load_veil_hold()["sig:veil-test"]
    assert active.missed_scans == 1
    assert active.consecutive_scans == 0


def _entry(status="HELD", lifecycle="life-1", updated="2026-11-29T00:00:00"):
    return {
        "signal_id": "sig:veil-test",
        "source_id": "src:veil-test",
        "signal": {"plane": "tech"},
        "status": status,
        "lifecycle_id": lifecycle,
        "first_seen_scan": "scan-1",
        "last_seen_scan": "scan-1",
        "updated_at": updated,
        "recurrence_count": 1,
        "consecutive_scans": 1,
        "missed_scans": 0,
        "observations": [
            {"scan_id": "scan-1", "timestamp": updated, "event": "held"}
        ],
    }


def test_durable_merge_tombstone_suppresses_stale_copy_of_same_lifecycle():
    stale = {"sig:veil-test": _entry("HELD", "life-1")}
    tombstone = {
        "__terminal__:sig:veil-test:life-1": _entry("PROMOTED", "life-1", "2026-11-29T00:01:00")
    }
    merged = durable._merge_veil_hold(stale, tombstone)

    assert "sig:veil-test" not in merged
    assert merged["__terminal__:sig:veil-test:life-1"]["status"] == "PROMOTED"


def test_durable_merge_preserves_new_lifecycle_alongside_old_tombstone():
    active = {"sig:veil-test": _entry("HELD", "life-2", "2026-11-29T00:02:00")}
    tombstone = {
        "__terminal__:sig:veil-test:life-1": _entry("EXPIRED", "life-1", "2026-11-29T00:01:00")
    }
    merged = durable._merge_veil_hold(active, tombstone)

    assert merged["sig:veil-test"]["lifecycle_id"] == "life-2"
    assert merged["__terminal__:sig:veil-test:life-1"]["status"] == "EXPIRED"


def test_durable_merge_unions_observations_idempotently():
    left = {"sig:veil-test": _entry("HELD", "life-1")}
    right_entry = _entry("HELD", "life-1", "2026-11-29T00:01:00")
    right_entry["observations"].append({
        "scan_id": "scan-2", "timestamp": "2026-11-29T00:01:00", "event": "sighting"
    })
    merged = durable._merge_veil_hold(left, {"sig:veil-test": right_entry})
    merged_again = durable._merge_veil_hold(merged, merged)

    assert len(merged["sig:veil-test"]["observations"]) == 2
    assert merged_again == merged


def test_warm_instance_hydration_reconciles_existing_veil_file(monkeypatch, tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    local_path = data_root / "veil_hold.json"
    local_path.write_text(json.dumps({"sig:veil-test": _entry("HELD", "life-1")}))

    remote = {
        "__terminal__:sig:veil-test:life-1": _entry(
            "PROMOTED", "life-1", "2026-11-29T00:01:00"
        )
    }
    monkeypatch.setattr(durable, "enabled", lambda: True)
    monkeypatch.setattr(durable, "_backend", lambda: "test")
    monkeypatch.setattr(
        durable, "_store_get_text",
        lambda path: json.dumps(remote) if path.endswith("/veil_hold.json") else None,
    )
    monkeypatch.setattr(durable.config, "VARA_DATA_ROOT", data_root)
    monkeypatch.setattr(durable.config, "OUTPUT_DIR", data_root / "output")
    monkeypatch.setattr(durable.config, "ensure_writable_data_root", lambda: None)
    monkeypatch.setattr(durable, "load_index", lambda: [])

    durable.hydrate_from_durable()
    hydrated = json.loads(local_path.read_text())
    assert "sig:veil-test" not in hydrated
    assert "__terminal__:sig:veil-test:life-1" in hydrated


def test_veil_state_counts_only_active_held_entries(monkeypatch, tmp_path):
    from src import tools

    state = tmp_path / "veil_hold.json"
    state.write_text(json.dumps({
        "active": _entry("HELD", "life-2"),
        "__terminal__:sig:veil-test:life-1": _entry("PROMOTED", "life-1"),
    }))
    monkeypatch.setattr(tools.config, "ensure_writable_data_root", lambda: None)
    monkeypatch.setattr(tools.config, "VEIL_HOLD_PATH", state)
    monkeypatch.setattr(tools.config, "VEIL_TRAJECTORIES_PATH", tmp_path / "trajectories.json")
    monkeypatch.setattr(tools.durable, "hydrate_from_durable", lambda: {"backend": "test"})

    result = tools.vara_get_veil_state({"include_trajectories": False})
    assert result["held_count"] == 1
    assert len(result["held_entries"]) == 1
    assert result["lifecycle_counts"] == {"HELD": 1, "PROMOTED": 1, "GOVERNED_PROMOTED": 0, "EXPIRED": 0}
    # Legacy auto-promotions are surfaced as awaiting disposition, and
    # the state is labelled seeded-or-live, never silently current.
    assert result["legacy_promoted_awaiting_review"] == 1


def test_durable_merge_counts_distinct_trailing_missed_scan_events():
    left = {"sig:veil-test": _entry("HELD", "life-1", "2026-11-29T00:01:00")}
    left_entry = left["sig:veil-test"]
    left_entry["missed_scans"] = 1
    left_entry["observations"].append({
        "scan_id": "scan-2", "timestamp": "2026-11-29T00:01:00", "event": "missed"
    })
    right_entry = _entry("HELD", "life-1", "2026-11-29T00:02:00")
    right_entry["observations"][0]["timestamp"] = "2026-11-29T00:00:00"
    right_entry["missed_scans"] = 1
    right_entry["observations"].append({
        "scan_id": "scan-3", "timestamp": "2026-11-29T00:02:00", "event": "missed"
    })
    merged = durable._merge_veil_hold(left, {"sig:veil-test": right_entry})
    assert merged["sig:veil-test"]["missed_scans"] == 2


def test_tombstoned_stale_lifecycle_cannot_beat_new_lifecycle_on_clock_skew():
    stale = _entry("HELD", "life-1", "2026-11-30T12:00:00")
    fresh = _entry("HELD", "life-2", "2026-11-29T00:02:00")
    tombstone = _entry("PROMOTED", "life-1", "2026-11-29T00:01:00")
    remote = {
        "sig:veil-test": stale,
        "__terminal__:sig:veil-test:life-1": tombstone,
    }
    merged = durable._merge_veil_hold({"sig:veil-test": fresh}, remote)
    assert merged["sig:veil-test"]["lifecycle_id"] == "life-2"
    assert "__terminal__:sig:veil-test:life-1" in merged


def test_legacy_veil_counters_survive_merge_without_observation_history():
    legacy = _entry("HELD", "legacy:scan-1")
    legacy["observations"] = []
    legacy["recurrence_count"] = 4
    legacy["consecutive_scans"] = 3
    legacy["missed_scans"] = 1
    merged = durable._merge_veil_hold({"sig:veil-test": legacy}, {})
    entry = merged["sig:veil-test"]
    assert entry["recurrence_count"] == 4
    assert entry["consecutive_scans"] == 3
    assert entry["missed_scans"] == 1


def test_failed_acquisition_plane_does_not_advance_missed_scan_ttl(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))
    veil.run_veil([_signal()], "scan-1")
    veil.run_veil([], "scan-2", unobserved_planes=["tech"])
    active = veil.load_veil_hold()["sig:veil-test"]
    assert active.missed_scans == 0
    assert active.last_processed_scan == "scan-1"


def test_other_observed_planes_still_advance_missed_scan_ttl(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))
    veil.run_veil([_signal()], "scan-1")
    veil.run_veil([], "scan-2", unobserved_planes=["scientific"])
    active = veil.load_veil_hold()["sig:veil-test"]
    assert active.missed_scans == 1
    assert active.last_processed_scan == "scan-2"


def test_legacy_terminal_lifecycle_does_not_suppress_other_signal_from_same_scan():
    terminal = _entry("PROMOTED", "legacy:scan-1")
    terminal.pop("lifecycle_id")
    terminal["signal_id"] = "sig:terminal"
    terminal_key = "__terminal__:sig:terminal:legacy:scan-1"

    active = _entry("HELD", "legacy:scan-1")
    active.pop("lifecycle_id")
    active["signal_id"] = "sig:active"

    merged = durable._merge_veil_hold(
        {"sig:active": active},
        {terminal_key: terminal},
    )

    assert merged[terminal_key]["status"] == "PROMOTED"
    assert merged["sig:active"]["status"] == "HELD"
    assert merged["sig:active"]["signal_id"] == "sig:active"


def test_warm_hydration_preserves_unrelated_legacy_lifecycle(monkeypatch, tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    local_path = data_root / "veil_hold.json"

    active = _entry("HELD", "legacy:scan-1")
    active.pop("lifecycle_id")
    active["signal_id"] = "sig:active"
    local_path.write_text(json.dumps({"sig:active": active}))

    terminal = _entry("PROMOTED", "legacy:scan-1")
    terminal.pop("lifecycle_id")
    terminal["signal_id"] = "sig:terminal"
    remote = {
        "__terminal__:sig:terminal:legacy:scan-1": terminal,
    }

    monkeypatch.setattr(durable, "enabled", lambda: True)
    monkeypatch.setattr(durable, "_backend", lambda: "test")
    monkeypatch.setattr(
        durable, "_store_get_text",
        lambda path: json.dumps(remote) if path.endswith("/veil_hold.json") else None,
    )
    monkeypatch.setattr(durable.config, "VARA_DATA_ROOT", data_root)
    monkeypatch.setattr(durable.config, "OUTPUT_DIR", data_root / "output")
    monkeypatch.setattr(durable.config, "ensure_writable_data_root", lambda: None)
    monkeypatch.setattr(durable, "load_index", lambda: [])

    durable.hydrate_from_durable()
    hydrated = json.loads(local_path.read_text())

    assert hydrated["sig:active"]["status"] == "HELD"
    assert hydrated["sig:active"]["signal_id"] == "sig:active"
    assert "__terminal__:sig:terminal:legacy:scan-1" in hydrated


def test_missed_scans_accrue_only_on_observed_planes(monkeypatch, tmp_path):
    """Operator ruling 2026-11-30: a plane the scan never requested is
    not evidence of absence. TTL accrues only on observed planes."""
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1")  # tech signal held
    # Scans that never requested tech must not age the tech hold, no
    # matter how many of them run (TTL is 3).
    for i in range(2, 6):
        veil.run_veil([], f"scan-{i}", observed_planes=["economic"])
    entry = veil.load_veil_hold()["sig:veil-test"]
    assert entry.status == "HELD"
    assert entry.missed_scans == 0
    # Scans that did observe tech and did not see it age the hold to
    # expiry on the third miss.
    veil.run_veil([], "scan-6", observed_planes=["tech"])
    veil.run_veil([], "scan-7", observed_planes=["tech", "economic"])
    report = veil.run_veil([], "scan-8", observed_planes=["tech"])
    assert report.expired == 1


def test_observed_planes_flag_review_due_on_recurrence(monkeypatch, tmp_path):
    """Evidence-only rule: an observed-plane recurrence flags review_due;
    it does not promote."""
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1", observed_planes=["tech"])
    second = veil.run_veil([_signal()], "scan-2", observed_planes=["tech"])
    assert second.promoted == 0
    assert len(second.review_due_signals) == 1

"""Evidence-only Veil rule (operator ruling 2026-12-12,
transition-veil-promotion-d25): run_veil never promotes; recurrence is
evidence, recorded, and a trigger for review — never authority.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor" / "vara")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import vara_veil_vault as veil  # noqa: E402
import vara_scan  # noqa: E402


def _signal(sid="sig:evidence-test"):
    return {
        "signal_id": sid,
        "source_id": f"src:{sid}",
        "observation_id": f"obs:{sid}",
        "plane": "tech",
        "title": "Evidence-only test signal",
        "content": "A stable signal used to test the evidence-only rule.",
    }


def test_run_veil_never_promotes_on_recurrence(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    first = veil.run_veil([_signal()], "scan-1")
    second = veil.run_veil([_signal()], "scan-2")
    third = veil.run_veil([_signal()], "scan-3")

    for report in (first, second, third):
        assert report.promoted == 0
        assert report.promoted_signals == []
    assert second.held_over == 1
    assert third.held_over == 1
    entry = veil.load_veil_hold()["sig:evidence-test"]
    assert entry.status == "HELD"
    assert entry.recurrence_count == 3
    assert entry.consecutive_scans == 3


def test_recurrence_at_threshold_flags_review_due_once(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1")
    second = veil.run_veil([_signal()], "scan-2")
    third = veil.run_veil([_signal()], "scan-3")

    assert len(second.review_due_signals) == 1
    assert second.review_due_signals[0]["veil_review_due"] is True
    # Flagged once per lifecycle: the third sighting does not re-flag.
    assert third.review_due_signals == []
    entry = veil.load_veil_hold()["sig:evidence-test"]
    assert entry.review_due is True
    assert [e["event"] for e in entry.observations].count("review_due") == 1


def test_output_composition_excludes_veil_held_signals(monkeypatch, tmp_path):
    """Output signals are the passed set only — even a review-due held
    signal is never merged into the output."""
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))

    veil.run_veil([_signal()], "scan-1")
    report = veil.run_veil([_signal()], "scan-2")
    assert len(report.review_due_signals) == 1

    passed = [{"signal_id": "sig:passed", "content": "passed"}]
    output = vara_scan.compose_output_signals(passed, report)
    assert output == passed
    assert all(s.get("signal_id") != "sig:evidence-test" for s in output)
    # Even a report carrying promoted_signals (legacy shape) is ignored.
    report.promoted_signals = [dict(_signal())]
    assert vara_scan.compose_output_signals(passed, report) == passed


def test_routing_promoted_is_zero_and_review_due_counted(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))
    veil.run_veil([_signal()], "scan-1")
    report = veil.run_veil([_signal()], "scan-2")
    assert report.promoted == 0
    assert len(report.review_due_signals) == 1


def test_legacy_promoted_state_loads_as_awaiting_review_tombstone(monkeypatch, tmp_path):
    """Stored PROMOTED entries (old auto-promote rule) load as terminal
    tombstones marked legacy, awaiting disposition — never grandfathered
    into the live path and never re-entering it as held."""
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))
    legacy = {
        "sig:legacy": {
            "source_id": "src:legacy",
            "signal": _signal("sig:legacy"),
            "first_seen_scan": "scan-old",
            "last_seen_scan": "scan-old",
            "observation_id": "obs:legacy",
            "signal_id": "sig:legacy",
            "recurrence_count": 2,
            "consecutive_scans": 2,
            "missed_scans": 0,
            "status": "PROMOTED",
            "observations": [],
            "lifecycle_id": "legacy-lifecycle",
            "updated_at": "scan-old",
            "last_processed_scan": "scan-old",
        }
    }
    state.write_text(json.dumps(legacy))
    loaded = veil.load_veil_hold()
    assert len(loaded) == 1
    key, entry = next(iter(loaded.items()))
    assert key.startswith("__terminal__:")
    assert entry.status == "PROMOTED"
    assert entry.legacy_promotion is True
    assert entry.review_due is True
    # A later sighting starts a NEW lifecycle; the tombstone stays put.
    report = veil.run_veil([_signal("sig:legacy")], "scan-new")
    assert report.promoted == 0
    active = veil.load_veil_hold()["sig:legacy"]
    assert active.status == "HELD"
    assert active.lifecycle_id != "legacy-lifecycle"


def test_expired_still_tombstoned_and_never_promoted(monkeypatch, tmp_path):
    state = tmp_path / "veil_hold.json"
    monkeypatch.setattr(veil, "VEIL_HOLD_PATH", str(state))
    veil.run_veil([_signal()], "scan-1")
    veil.run_veil([], "scan-2")
    veil.run_veil([], "scan-3")
    report = veil.run_veil([], "scan-4")
    assert report.expired == 1
    assert report.promoted == 0
    stored = json.loads(state.read_text())
    terminal = [v for k, v in stored.items() if k.startswith("__terminal__:")]
    assert len(terminal) == 1
    assert terminal[0]["status"] == "EXPIRED"

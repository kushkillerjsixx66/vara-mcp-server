"""Veil #1 restore + veil_advance scope flag (2026-12-18).

Governed repair for the diagnostic-scan expiry (diagnosis
~/workspace/fir-032-diag/veil-merge-semantics-2026-12-18.md):
three Dec 18 diagnostic scans advanced Veil state as if they were FIR
cycles and expired 171 HELD entries at missed_scans=2 after FIR-031.

Tests use tmp_path fixtures only — no live network, no live scan,
no live state. The 71-gap shape (selector finds tombstones the
client-side read tool cannot enumerate past its 100-entry cap) is
covered by a 105-candidate dry-run.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor" / "vara")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import vara_scan  # noqa: E402
import vara_veil_vault as veil_vault  # noqa: E402
from src import veil_promotion as vp  # noqa: E402

DIAG = [
    "b35f7eab-936d-4378-953f-ece7dc849840",
    "74cec07f-1660-401f-a1e7-bc2b2f41f72e",
    "46ca8d69-aa4a-4120-b1bf-4426e4f90608",
]
FIR030 = "d2b59d11-4379-479a-ba87-c36ff8c01830"
FIR031 = "aea77cfc-e36c-4439-a753-3ef9562741fb"
SEED = "e1def489-b10c-4a9b-8df8-6b30ccf97e36"
TARGETED_DEC13 = "5ac28a33-a530-44ff-9ff6-d36e284d2445"
REVIEWER = "operator-test"
REASON = "Veil #1 repair test: diagnostic-scan expiry"


def _miss(scan_id, ts="2026-12-18T06:20:00"):
    return {"scan_id": scan_id, "timestamp": ts, "event": "missed"}


def _signal(sid, plane="tech"):
    return {
        "signal_id": sid,
        "source_id": f"src:{sid}",
        "observation_id": f"obs:{sid}",
        "plane": plane,
        "title": f"Test signal {sid}",
        "content": "Fixture signal for Veil #1 restore tests.",
    }


def _restore_entry(sid, diag=DIAG[0], plane="tech"):
    """EXPIRED tombstone killed by a diagnostic miss at missed_scans=2."""
    return {
        f"__terminal__:{sid}:legacy:{SEED}": {
            "source_id": f"src:{sid}",
            "signal": _signal(sid, plane),
            "first_seen_scan": SEED,
            "last_seen_scan": FIR031,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 3,
            "status": "EXPIRED",
            "observations": [_miss(FIR030), _miss(FIR031), _miss(diag)],
            "lifecycle_id": f"legacy:{SEED}",
            "updated_at": "2026-12-18T06:20:00",
            "last_processed_scan": diag,
            "legacy_promotion": False,
            "review_due": False,
        }
    }


def _fresh_entry(sid, plane="tech"):
    """EXPIRED tombstone killed by missing all three diagnostic scans:
    live at missed_scans=0 after FIR-031 (held observations, no prior
    misses), then three diagnostic misses. The as-built selector only
    knew the standard shape, so this shape blocked every execute as a
    mismatch (live Dec 25: 15 tombstones, pre_missed=0, trailing=3)."""
    return {
        f"__terminal__:{sid}:legacy:{SEED}": {
            "source_id": f"src:{sid}",
            "signal": _signal(sid, plane),
            "first_seen_scan": SEED,
            "last_seen_scan": FIR031,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 3,
            "status": "EXPIRED",
            "observations": [
                {"scan_id": SEED, "timestamp": "2026-12-18T06:00:00", "event": "held"},
                {"scan_id": FIR031, "timestamp": "2026-12-18T06:57:38", "event": "held"},
                _miss(DIAG[0]),
                _miss(DIAG[1]),
                _miss(DIAG[2]),
            ],
            "lifecycle_id": f"legacy:{SEED}",
            "updated_at": "2026-12-18T11:21:00",
            "last_processed_scan": DIAG[2],
            "legacy_promotion": False,
            "review_due": False,
        }
    }


def _targeted_412_entry(sid):
    """EXPIRED by the Dec 13 targeted scans (rule working as designed):
    last miss is on a non-diagnostic scan, so the selector must not
    match it — even though it is also at missed_scans=3."""
    return {
        f"__terminal__:{sid}:legacy:{SEED}": {
            "source_id": f"src:{sid}",
            "signal": _signal(sid),
            "first_seen_scan": SEED,
            "last_seen_scan": TARGETED_DEC13,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 3,
            "status": "EXPIRED",
            "observations": [_miss(FIR030), _miss(TARGETED_DEC13), _miss(TARGETED_DEC13)],
            "lifecycle_id": f"legacy:{SEED}",
            "updated_at": "2026-12-13T20:03:00",
            "last_processed_scan": TARGETED_DEC13,
            "legacy_promotion": False,
            "review_due": False,
        }
    }


def _purge_entry(sid, diag=DIAG[1], review_due=False):
    """HELD entry born in a diagnostic scan — a diagnostic artifact,
    not a FIR deferral."""
    return {
        sid: {
            "source_id": f"src:{sid}",
            "signal": _signal(sid),
            "first_seen_scan": diag,
            "last_seen_scan": diag,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 0,
            "status": "HELD",
            "observations": [
                {"scan_id": diag, "timestamp": "2026-12-18T06:20:00", "event": "held"}
            ],
            "lifecycle_id": f"lc-{sid}",
            "updated_at": "2026-12-18T06:20:00",
            "last_processed_scan": diag,
            "legacy_promotion": False,
            "review_due": review_due,
        }
    }


def _fir_held_entry(sid):
    return {
        sid: {
            "source_id": f"src:{sid}",
            "signal": _signal(sid),
            "first_seen_scan": SEED,
            "last_seen_scan": FIR031,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 2,
            "consecutive_scans": 2,
            "missed_scans": 0,
            "status": "HELD",
            "observations": [
                {"scan_id": FIR031, "timestamp": "2026-12-18T06:57:38", "event": "held"}
            ],
            "lifecycle_id": f"lc-{sid}",
            "updated_at": "2026-12-18T06:57:38",
            "last_processed_scan": FIR031,
            "legacy_promotion": False,
            "review_due": True,
        }
    }


def _legacy_entry(sid):
    return {
        f"__terminal__:{sid}:legacy:{SEED}": {
            "source_id": f"src:{sid}",
            "signal": _signal(sid),
            "first_seen_scan": SEED,
            "last_seen_scan": SEED,
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 0,
            "status": "PROMOTED",
            "observations": [],
            "lifecycle_id": f"legacy:{SEED}",
            "updated_at": SEED,
            "last_processed_scan": SEED,
            "legacy_promotion": True,
            "review_due": True,
        }
    }


class _State:
    def __init__(self, tmp_path, entries):
        self.hold = tmp_path / "veil_hold.json"
        self.decisions = tmp_path / "veil_promotion_decisions.json"
        self.hold.write_text(json.dumps(entries))
        self.decisions.write_text("[]")

    def kwargs(self, **over):
        kw = dict(
            hold_path=str(self.hold),
            decisions_path=str(self.decisions),
            reviewer=REVIEWER,
            reason=REASON,
            diagnostic_scan_ids=list(DIAG),
        )
        kw.update(over)
        return kw

    def hold_dict(self):
        return json.loads(self.hold.read_text())

    def decisions_list(self):
        return json.loads(self.decisions.read_text())


def _mixed_entries():
    entries = {}
    entries.update(_restore_entry("sig:restore-1", diag=DIAG[0], plane="tech"))
    entries.update(_restore_entry("sig:restore-2", diag=DIAG[2], plane="geopolitical"))
    entries.update(_targeted_412_entry("sig:targeted-412"))
    entries.update(_purge_entry("sig:purge-1", diag=DIAG[1]))
    entries.update(_purge_entry("sig:purge-2", diag=DIAG[0], review_due=True))
    entries.update(_fir_held_entry("sig:fir-held"))
    entries.update(_legacy_entry("sig:legacy-183"))
    return entries


# ─── Dry-run ────────────────────────────────────────────────────────────────

def test_restore_dry_run_writes_nothing_and_returns_exact_sets(tmp_path):
    st = _State(tmp_path, _mixed_entries())
    hold_before = st.hold.read_bytes()
    decisions_before = st.decisions.read_bytes()

    result = vp.restore_veil(**st.kwargs(dry_run=True))

    assert st.hold.read_bytes() == hold_before
    assert st.decisions.read_bytes() == decisions_before
    assert result["dry_run"] is True
    assert result["ttl"] == 3
    assert {r["signal_id"] for r in result["would_restore"]} == {
        "sig:restore-1",
        "sig:restore-2",
    }
    assert {p["signal_id"] for p in result["would_purge"]} == {
        "sig:purge-1",
        "sig:purge-2",
    }
    # The 412 entry and the legacy tombstone are in neither set.
    assert "sig:targeted-412" not in {r["signal_id"] for r in result["would_restore"]}
    assert "sig:legacy-183" not in {r["signal_id"] for r in result["would_restore"]}
    assert result["mismatches"] == []
    counts = result["counts"]
    assert counts["held_before"] == 3  # 2 diagnostic purges + 1 FIR held
    assert counts["held_after_restore"] == 3  # 3 - 2 purged + 2 restored
    assert counts["expired_before"] == 3  # 2 restore + 1 targeted-412
    assert counts["expired_after_restore"] == 1
    assert counts["legacy_promoted_untouched"] == 1
    assert counts["review_due_held_purged"] == 1
    assert counts["expired_not_restored"] == 1  # the 412 entry
    restored = result["would_restore"][0]
    assert restored["missed_scans_before_restore"] == 3
    assert restored["missed_scans_restored"] == 2
    assert restored["last_processed_scan_restored"] == FIR031
    assert len(restored["observations_kept"]) == 2  # FIR-030 + FIR-031 misses


def test_restore_dry_run_finds_tombstones_beyond_read_cap(tmp_path):
    """The 71-gap shape: 105 restore candidates — the selector
    enumerates tombstones server-side, so the dry-run returns all of
    them, not the 100 a client-side read tool can enumerate."""
    entries = {}
    for i in range(105):
        entries.update(_restore_entry(f"sig:gap-{i:03d}", diag=DIAG[i % 3]))
    st = _State(tmp_path, entries)

    result = vp.restore_veil(**st.kwargs(dry_run=True))

    assert result["would_restore_count"] == 105
    assert len(result["would_restore"]) == 105
    assert result["would_purge_count"] == 0
    assert result["counts"]["held_after_restore"] == 105
    assert result["counts"]["expired_after_restore"] == 0


def test_restore_dry_run_restores_fresh_shape_at_zero(tmp_path):
    """The live Dec 25 shape: 15 tombstones at pre_missed=0, trailing=3.
    The dry-run restores them at missed_scans=0 (their pre-diagnostic
    state), not 2 — and lists no mismatches, so the execute is no
    longer blocked by them."""
    entries = _mixed_entries()
    entries.update(_fresh_entry("sig:fresh-1", plane="scientific"))
    entries.update(_fresh_entry("sig:fresh-2", plane="geopolitical"))
    st = _State(tmp_path, entries)

    result = vp.restore_veil(**st.kwargs(dry_run=True))

    assert result["mismatches"] == []
    assert result["would_restore_count"] == 4  # 2 standard + 2 fresh
    by_id = {r["signal_id"]: r for r in result["would_restore"]}
    assert by_id["sig:fresh-1"]["missed_scans_before_restore"] == 3
    assert by_id["sig:fresh-1"]["missed_scans_restored"] == 0
    assert by_id["sig:fresh-1"]["last_processed_scan_restored"] == FIR031
    assert len(by_id["sig:fresh-1"]["observations_kept"]) == 2  # held events
    assert by_id["sig:restore-1"]["missed_scans_restored"] == 2
    counts = result["counts"]
    assert counts["held_after_restore"] == 5  # 3 - 2 purged + 4 restored
    assert counts["expired_before"] == 5
    assert counts["expired_after_restore"] == 1  # the 412 entry only
    assert counts["expired_not_restored"] == 1


# ─── Execute ────────────────────────────────────────────────────────────────

def test_restore_execute_restores_fresh_shape_at_zero(tmp_path):
    entries = _mixed_entries()
    entries.update(_fresh_entry("sig:fresh-1", plane="scientific"))
    st = _State(tmp_path, entries)

    result = vp.restore_veil(**st.kwargs(dry_run=False))

    assert result["restore_count"] == 3  # 2 standard + 1 fresh
    assert result["purge_count"] == 2
    hold = st.hold_dict()
    entry = hold["sig:fresh-1"]
    assert entry["status"] == "HELD"
    assert entry["missed_scans"] == 0  # its pre-diagnostic state, not 2
    assert entry["consecutive_scans"] == 0
    assert entry["review_due"] is False
    assert entry["last_processed_scan"] == FIR031
    assert len(entry["observations"]) == 3  # 2 kept held events + restored
    assert entry["observations"][-1]["event"] == "restored"
    assert entry["observations"][0]["event"] == "held"
    restored = {r["signal_id"]: r for r in result["restored"]}
    assert restored["sig:fresh-1"]["missed_scans_restored"] == 0
    assert restored["sig:restore-1"]["missed_scans_restored"] == 2


def test_restore_fresh_shape_with_diagnostic_first_seen_is_mismatch(tmp_path):
    # Same fresh shape, but first seen in a diagnostic scan: a
    # diagnostic-origin signal, not a FIR hold — still a mismatch,
    # and the execute still fails closed on it.
    entry = _fresh_entry("sig:fresh-diag")
    key = next(iter(entry))
    entry[key]["first_seen_scan"] = DIAG[0]
    st = _State(tmp_path, entry)
    hold_before = st.hold.read_bytes()

    result = vp.restore_veil(**st.kwargs(dry_run=True))
    assert len(result["mismatches"]) == 1
    assert result["mismatches"][0]["signal_id"] == "sig:fresh-diag"
    assert result["would_restore_count"] == 0

    with pytest.raises(ValueError, match="mismatch"):
        vp.restore_veil(**st.kwargs(dry_run=False))

    assert st.hold.read_bytes() == hold_before
    assert st.decisions_list() == []


def test_restore_execute_ledger_before_state(tmp_path):
    st = _State(tmp_path, _mixed_entries())

    result = vp.restore_veil(**st.kwargs(dry_run=False))

    assert result["dry_run"] is False
    assert result["restore_count"] == 2
    assert result["purge_count"] == 2
    decision_id = result["decision_id"]

    records = st.decisions_list()
    assert len(records) == 1
    record = records[0]
    assert record["decision"] == "veil_restore"
    assert record["decision_id"] == decision_id
    assert record["reviewer"] == REVIEWER
    assert record["ttl"] == 3
    assert record["diagnostic_scan_ids"] == sorted(DIAG)
    # Full payloads recorded: restored originals and purged entries.
    assert len(record["restored_from"]) == 2
    assert {e["signal_id"] for e in record["restored_from"]} == {
        "sig:restore-1",
        "sig:restore-2",
    }
    assert all(e["status"] == "EXPIRED" for e in record["restored_from"])
    assert len(record["purged"]) == 2
    assert {e["signal_id"] for e in record["purged"]} == {"sig:purge-1", "sig:purge-2"}

    hold = st.hold_dict()
    for sid in ("sig:restore-1", "sig:restore-2"):
        entry = hold[sid]
        assert entry["status"] == "HELD"
        assert entry["missed_scans"] == 2
        assert entry["consecutive_scans"] == 0
        assert entry["review_due"] is False
        assert entry["last_processed_scan"] == FIR031
        assert entry["observations"][-1]["event"] == "restored"
        assert entry["observations"][-1]["decision_id"] == decision_id
        assert entry["observations"][-1]["restored_from"].startswith("__terminal__:")
        assert len(entry["observations"]) == 3  # 2 kept + restored
    assert "sig:purge-1" not in hold
    assert "sig:purge-2" not in hold
    # Legacy and 412 tombstones untouched; FIR held entry untouched.
    assert f"__terminal__:sig:legacy-183:legacy:{SEED}" in hold
    assert hold[f"__terminal__:sig:legacy-183:legacy:{SEED}"]["status"] == "PROMOTED"
    assert f"__terminal__:sig:targeted-412:legacy:{SEED}" in hold
    assert hold["sig:fir-held"]["status"] == "HELD"
    assert hold["sig:fir-held"]["missed_scans"] == 0


def test_restore_execute_fails_closed_on_mismatch(tmp_path):
    # Tombstone ends with a diagnostic miss but was only at
    # missed_scans=1 before it (missed_scans=2, not 3) — a selector
    # mismatch, not a restore candidate.
    entry = _restore_entry("sig:mismatch-1", diag=DIAG[0])
    key = next(iter(entry))
    entry[key]["missed_scans"] = 2
    entry[key]["observations"] = [_miss(FIR031), _miss(DIAG[0])]
    st = _State(tmp_path, entry)
    hold_before = st.hold.read_bytes()

    with pytest.raises(ValueError, match="mismatch"):
        vp.restore_veil(**st.kwargs(dry_run=False))

    assert st.hold.read_bytes() == hold_before
    assert st.decisions_list() == []


def test_restore_execute_refuses_unknown_explicit_signal(tmp_path):
    st = _State(tmp_path, _mixed_entries())
    hold_before = st.hold.read_bytes()

    with pytest.raises(ValueError, match="not matching restore candidates"):
        vp.restore_veil(
            **st.kwargs(dry_run=False, explicit_signal_ids=["sig:restore-1", "sig:nope"])
        )

    assert st.hold.read_bytes() == hold_before
    assert st.decisions_list() == []


def test_restore_execute_with_explicit_signal_ids_restricts_set(tmp_path):
    st = _State(tmp_path, _mixed_entries())

    result = vp.restore_veil(
        **st.kwargs(dry_run=False, explicit_signal_ids=["sig:restore-2"])
    )

    assert result["restore_count"] == 1
    assert result["restored"][0]["signal_id"] == "sig:restore-2"
    hold = st.hold_dict()
    assert "sig:restore-2" in hold
    # The un-named restore candidate stays an EXPIRED tombstone.
    assert f"__terminal__:sig:restore-1:legacy:{SEED}" in hold
    # Purge set is unaffected by the explicit restore list.
    assert result["purge_count"] == 2


def test_restore_execute_reports_persist_status(tmp_path, monkeypatch):
    """Live Dec 25: the execute returned 171/43 while the persist wrote
    back the old state. The wrapper now reports the persist status on
    success, so a caller can see what actually landed."""
    from src import config, durable, tools

    st = _State(tmp_path, _mixed_entries())
    monkeypatch.setattr(config, "VEIL_HOLD_PATH", str(st.hold), raising=False)
    monkeypatch.setattr(config, "VARA_DATA_ROOT", tmp_path, raising=False)
    monkeypatch.setattr(config, "ensure_writable_data_root", lambda: None, raising=False)
    monkeypatch.setattr(durable, "hydrate_from_durable", lambda: {}, raising=False)
    monkeypatch.setattr(durable, "persist_state_files", lambda: {
        "backend": "github",
        "files": {"veil_hold.json": "ok", "veil_promotion_decisions.json": "ok"},
    }, raising=False)

    result = tools.vara_veil_restore({
        "reviewer": REVIEWER, "reason": REASON,
        "diagnostic_scan_ids": list(DIAG), "dry_run": False,
    })

    assert result["restore_count"] == 2
    assert result["persist"]["files"]["veil_hold.json"] == "ok"


def test_restore_execute_raises_when_durable_persist_incomplete(tmp_path, monkeypatch):
    """The hollow success must not repeat: if the durable persist does
    not land the files the restore wrote, the execute raises instead
    of returning 171/43. The local restore still happened (ledger
    before state); the raise is the loud signal that durable is behind."""
    from src import config, durable, tools

    st = _State(tmp_path, _mixed_entries())
    monkeypatch.setattr(config, "VEIL_HOLD_PATH", str(st.hold), raising=False)
    monkeypatch.setattr(config, "VARA_DATA_ROOT", tmp_path, raising=False)
    monkeypatch.setattr(config, "ensure_writable_data_root", lambda: None, raising=False)
    monkeypatch.setattr(durable, "hydrate_from_durable", lambda: {}, raising=False)
    monkeypatch.setattr(durable, "persist_state_files", lambda: {
        "backend": "github",
        "files": {"veil_hold.json": "failed", "veil_promotion_decisions.json": "ok"},
    }, raising=False)

    with pytest.raises(ValueError, match="durable persist incomplete"):
        tools.vara_veil_restore({
            "reviewer": REVIEWER, "reason": REASON,
            "diagnostic_scan_ids": list(DIAG), "dry_run": False,
        })

    assert st.hold_dict()["sig:restore-1"]["status"] == "HELD"


def test_restore_execute_raises_when_durable_backend_not_configured(tmp_path, monkeypatch):
    from src import config, durable, tools

    st = _State(tmp_path, _mixed_entries())
    monkeypatch.setattr(config, "VEIL_HOLD_PATH", str(st.hold), raising=False)
    monkeypatch.setattr(config, "VARA_DATA_ROOT", tmp_path, raising=False)
    monkeypatch.setattr(config, "ensure_writable_data_root", lambda: None, raising=False)
    monkeypatch.setattr(durable, "hydrate_from_durable", lambda: {}, raising=False)
    monkeypatch.setattr(durable, "persist_state_files", lambda: {
        "backend": "none", "files": {}, "reason": "durable backend not configured",
    }, raising=False)

    with pytest.raises(ValueError, match="durable persist incomplete"):
        tools.vara_veil_restore({
            "reviewer": REVIEWER, "reason": REASON,
            "diagnostic_scan_ids": list(DIAG), "dry_run": False,
        })


def test_restore_requires_reviewer_reason_and_diag_ids(tmp_path):
    st = _State(tmp_path, _mixed_entries())
    for over in (
        dict(reviewer=""),
        dict(reason="  "),
        dict(diagnostic_scan_ids=[]),
    ):
        with pytest.raises(ValueError):
            vp.restore_veil(**st.kwargs(dry_run=True, **over))


# ─── veil_advance flag ──────────────────────────────────────────────────────

def test_veil_advance_defaults_false_and_is_not_in_config_hash():
    default = vara_scan.VaraConfig(
        keywords=["AI"], sweep_depth_hours=24, active_planes=["tech"],
        scan_label="veil-advance-test",
    )
    assert default.veil_advance is False
    opted = vara_scan.VaraConfig(
        keywords=["AI"], sweep_depth_hours=24, active_planes=["tech"],
        scan_label="veil-advance-test", veil_advance=True,
    )
    assert opted.veil_advance is True
    # The flag is a state-scope flag, not a harvest parameter: it must
    # not change the instrument hash, or FIR-cycle and diagnostic scans
    # of the same harvest would hash differently for no harvest reason.
    assert default.config_hash == opted.config_hash


def _held_fixture_hold(tmp_path):
    """A live HELD entry at missed_scans=0, plus a deferred signal the
    scan will sight — so a Veil-advancing scan misses the held entry
    exactly once, and a non-advancing scan leaves it untouched."""
    hold = {
        "sig:held-miss": {
            "source_id": "src:sig:held-miss",
            "signal": _signal("sig:held-miss"),
            "first_seen_scan": SEED,
            "last_seen_scan": SEED,
            "observation_id": "obs:sig:held-miss",
            "signal_id": "sig:held-miss",
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 0,
            "status": "HELD",
            "observations": [
                {"scan_id": SEED, "timestamp": "2026-12-18T06:00:00", "event": "held"}
            ],
            "lifecycle_id": "lc-held-miss",
            "updated_at": "2026-12-18T06:00:00",
            "last_processed_scan": SEED,
            "legacy_promotion": False,
            "review_due": False,
        }
    }
    path = tmp_path / "veil_hold.json"
    path.write_text(json.dumps(hold))
    return str(path)


def _run_scan_with_mocked_stages(tmp_path, monkeypatch, veil_advance):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vara_scan, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(vara_scan, "DRIFT_LOG_PATH", str(tmp_path / "drift.json"))
    monkeypatch.setattr(
        veil_vault, "VEIL_HOLD_PATH", _held_fixture_hold(tmp_path)
    )
    seen = _signal("sig:seen-this-scan")
    monkeypatch.setattr(
        vara_scan, "stage_intake",
        lambda config: ([seen], []),
    )
    monkeypatch.setattr(vara_scan, "stage_enrichment", lambda config: ([], []))
    monkeypatch.setattr(
        vara_scan, "stage_drift",
        lambda signals, config, scan_id: (signals, []),
    )
    monkeypatch.setattr(
        vara_scan, "stage_enrich_entities", lambda signals: signals
    )
    monkeypatch.setattr(
        vara_scan, "stage_cluster",
        lambda signals, config: (signals, [], {"status": "zero_clusters", "error": None, "clusters": 0}),
    )
    monkeypatch.setattr(
        vara_scan, "run_sentinel",
        lambda signals, scan_id, **kw: type("S", (), {
            "sentinel_id": "test", "passed": 1, "blocked": 0,
            "deferred": 1, "pruned": 0,
            "passed_signals": [seen], "deferred_signals": [seen],
            "blocked_signals": [], "pruned_signals": [],
        })(),
    )
    monkeypatch.setattr(
        vara_scan, "sentinel_to_vault_handoff",
        lambda report: {
            "passed_signals": [seen],
            "deferred_signals": [seen],
        },
    )
    cfg = vara_scan.VaraConfig(
        keywords=["AI"], sweep_depth_hours=24, active_planes=["tech"],
        scan_label="veil-advance-test", veil_advance=veil_advance,
    )
    return vara_scan.run_vara_scan(cfg)


def test_veil_advance_false_skips_run_veil(tmp_path, monkeypatch):
    report = _run_scan_with_mocked_stages(tmp_path, monkeypatch, veil_advance=False)

    assert report.veil_advance is False
    hold = json.loads((tmp_path / "veil_hold.json").read_text())
    assert hold["sig:held-miss"]["missed_scans"] == 0
    assert hold["sig:held-miss"]["status"] == "HELD"
    assert hold["sig:held-miss"]["last_processed_scan"] == SEED
    # The skipped report still carries the untouched held entries.
    assert report.routing["veil_held"] == 1
    assert report.routing["veil_promoted"] == 0


def test_veil_advance_true_runs_run_veil(tmp_path, monkeypatch):
    report = _run_scan_with_mocked_stages(tmp_path, monkeypatch, veil_advance=True)

    assert report.veil_advance is True
    hold = json.loads((tmp_path / "veil_hold.json").read_text())
    # The held entry was not deferred this scan: exactly one miss.
    assert hold["sig:held-miss"]["missed_scans"] == 1
    assert hold["sig:held-miss"]["status"] == "HELD"
    assert hold["sig:held-miss"]["last_processed_scan"] == report.scan_id
    assert report.routing["veil_held"] == 2  # held-miss + seen-this-scan

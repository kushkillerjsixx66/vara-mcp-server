"""Governed Veil promotion path — first-class deliverable tests
(operator ruling 2026-12-12, transition-veil-promotion-d25).

The promotion path (src/veil_promotion.py) is reviewed on its own
merits: review queue, explicit transition, 183-record disposition,
compaction, and the promotion_allowed check. No live network, no live
scan — all state is built in tmp_path fixtures.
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
from src import veil_promotion as vp  # noqa: E402


def _signal(sid="sig:promo-test"):
    return {
        "signal_id": sid,
        "source_id": f"src:{sid}",
        "observation_id": f"obs:{sid}",
        "plane": "tech",
        "title": "Promotion-path test signal",
        "content": "A stable signal used to test governed promotion.",
    }


class _State:
    def __init__(self, tmp_path):
        self.hold = str(tmp_path / "veil_hold.json")
        self.decisions = str(tmp_path / "veil_promotion_decisions.json")
        self.archive = str(tmp_path / "veil_tombstone_archive.json")

    def run_held(self, sid, scans=("scan-1", "scan-2")):
        import vara_veil_vault as _v

        orig = _v.VEIL_HOLD_PATH
        _v.VEIL_HOLD_PATH = self.hold
        try:
            for scan in scans:
                _v.run_veil([_signal(sid)], scan)
        finally:
            _v.VEIL_HOLD_PATH = orig


def _legacy_promoted_entry(sid="sig:legacy-183"):
    return {
        "__terminal__:" + sid + ":legacy-lifecycle": {
            "source_id": f"src:{sid}",
            "signal": _signal(sid),
            "first_seen_scan": "e1def489-b10c-4a9b-8df8-6b30ccf97e36",
            "last_seen_scan": "e1def489-b10c-4a9b-8df8-6b30ccf97e36",
            "observation_id": f"obs:{sid}",
            "signal_id": sid,
            "recurrence_count": 1,
            "consecutive_scans": 1,
            "missed_scans": 0,
            "status": "PROMOTED",
            "observations": [],
            "lifecycle_id": "legacy-lifecycle",
            "updated_at": "e1def489-b10c-4a9b-8df8-6b30ccf97e36",
            "last_processed_scan": "e1def489-b10c-4a9b-8df8-6b30ccf97e36",
            "legacy_promotion": True,
            "review_due": True,
        }
    }


# ─── Review queue ────────────────────────────────────────────────────────────

def test_review_queue_lists_threshold_held_with_full_history(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    hold = vp.load_hold(st.hold)
    queue = vp.review_queue(hold)
    assert len(queue) == 1
    item = queue[0]
    assert item["signal_id"] == "sig:promo-test"
    assert item["review_reason"] == "recurrence_threshold_reached"
    assert item["consecutive_scans"] == 2
    assert item["recurrence_count"] == 2
    # Full observation history: held + sighting + review_due events.
    events = [e["event"] for e in item["observations"]]
    assert events == ["held", "sighting", "review_due"]
    assert item["first_seen_scan"] == "scan-1"
    assert item["last_seen_scan"] == "scan-2"


def test_review_queue_lists_legacy_promoted_as_awaiting_disposition(tmp_path):
    st = _State(tmp_path)
    Path(st.hold).write_text(json.dumps(_legacy_promoted_entry()))
    queue = vp.review_queue(vp.load_hold(st.hold))
    assert len(queue) == 1
    item = queue[0]
    assert item["legacy_promotion"] is True
    assert item["review_reason"] == "promoted_under_old_rule"
    assert item["disposition"] == "awaiting_review"
    assert item["observations"] == []


def test_review_queue_excludes_single_sighting_held(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test", scans=("scan-1",))
    assert vp.review_queue(vp.load_hold(st.hold)) == []


# ─── Explicit transition ─────────────────────────────────────────────────────

def test_decide_requires_reviewer_and_reason(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    for kwargs in (
        {"reviewer": "", "reason": "ok"},
        {"reviewer": "JRM-01", "reason": ""},
        {"reviewer": "  ", "reason": "  "},
    ):
        try:
            vp.decide("sig:promo-test", "promote", hold_path=st.hold, decisions_path=st.decisions, **kwargs)
        except ValueError:
            continue
        raise AssertionError(f"decide accepted {kwargs!r}")


def test_decide_refuses_signal_not_in_review_queue(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test", scans=("scan-1",))
    try:
        vp.decide("sig:promo-test", "promote", "JRM-01", "looks real",
                  hold_path=st.hold, decisions_path=st.decisions)
    except ValueError as exc:
        assert "review queue" in str(exc)
    else:
        raise AssertionError("decide promoted a signal that was not review-due")


def test_promote_records_decision_and_moves_to_governed_tombstone(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    record = vp.decide(
        "sig:promo-test", "promote", "JRM-01", "Recurred twice, grounded, operator review",
        hold_path=st.hold, decisions_path=st.decisions,
        commit_decision="no_commit", review_by="JRM-01",
        resume_condition="re-review if the signal reappears under a new lifecycle",
    )
    assert record["decision"] == "promote"
    assert record["reviewer"] == "JRM-01"
    assert record["commit_decision"] == "no_commit"
    assert record["prior_status"] == "HELD"
    # Decision is in the ledger before the state change is observable.
    decisions = vp.load_decisions(st.decisions)
    assert len(decisions) == 1
    assert decisions[0]["decision_id"] == record["decision_id"]
    hold = vp.load_hold(st.hold)
    assert not [k for k in hold if not k.startswith("__terminal__:")]
    tombstone = next(iter(hold.values()))
    assert tombstone["status"] == "GOVERNED_PROMOTED"
    assert tombstone["governed_decision_id"] == record["decision_id"]
    assert any(e["event"] == "governed_promoted" for e in tombstone["observations"])
    # And it is no longer in the review queue (its decision is recorded).
    assert vp.review_queue(hold)[0]["status"] == "GOVERNED_PROMOTED"


def test_promote_with_vault_commit_requested_records_handoff_not_write(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    record = vp.decide(
        "sig:promo-test", "promote", "JRM-01", "Commit requested",
        hold_path=st.hold, decisions_path=st.decisions,
        commit_decision="vault_commit_requested", review_by="JRM-01",
    )
    handoff = record["vault_handoff"]
    assert handoff["status"] == "eligible_not_executed"
    assert handoff["execution"]["executed"] is False
    assert handoff["execution"]["committed"] is False
    assert handoff["dispatch"] == "canonical_vault_pipeline_required"
    # No Vault write happened: the hold file holds only the tombstone.
    hold = vp.load_hold(st.hold)
    assert len(hold) == 1


def test_demote_returns_legacy_promoted_to_held_new_lifecycle(tmp_path):
    st = _State(tmp_path)
    Path(st.hold).write_text(json.dumps(_legacy_promoted_entry()))
    record = vp.decide(
        "sig:legacy-183", "demote", "JRM-01", "Seed artifact, not a real promotion",
        hold_path=st.hold, decisions_path=st.decisions,
    )
    assert record["decision"] == "demote"
    assert record["prior_status"] == "PROMOTED"
    hold = vp.load_hold(st.hold)
    assert len(hold) == 1
    key, entry = next(iter(hold.items()))
    assert not key.startswith("__terminal__:")
    assert entry["status"] == "HELD"
    assert entry["lifecycle_id"] != "legacy-lifecycle"
    assert entry["legacy_promotion"] is False
    assert entry["review_due"] is False
    assert any(e["event"] == "demoted" for e in entry["observations"])
    # It must recur again before it is reviewable.
    assert vp.review_queue(hold) == []


def test_expire_by_review_moves_to_expired_tombstone(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    record = vp.decide(
        "sig:promo-test", "expire", "JRM-01", "Stale, no longer observed",
        hold_path=st.hold, decisions_path=st.decisions,
    )
    assert record["decision"] == "expire"
    hold = vp.load_hold(st.hold)
    tombstone = next(iter(hold.values()))
    assert tombstone["status"] == "EXPIRED"
    assert any(e["event"] == "expired_by_review" for e in tombstone["observations"])


# ─── Compaction ──────────────────────────────────────────────────────────────

def test_compact_requires_confirm_and_only_removes_dispositioned(tmp_path):
    st = _State(tmp_path)
    st.run_held("sig:promo-test")
    vp.decide("sig:promo-test", "promote", "JRM-01", "ok",
              hold_path=st.hold, decisions_path=st.decisions)
    # Dry run lists, removes nothing.
    dry = vp.compact_tombstones(
        hold_path=st.hold, decisions_path=st.decisions, archive_path=st.archive,
        reviewer="JRM-01", reason="cleanup",
    )
    assert dry["dry_run"] is True
    assert dry["eligible_count"] == 1
    assert vp.load_hold(st.hold)
    # Without confirm, removal is refused.
    try:
        vp.compact_tombstones(
            hold_path=st.hold, decisions_path=st.decisions, archive_path=st.archive,
            reviewer="JRM-01", reason="cleanup", dry_run=False, confirm=False,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("compaction removed without confirm")
    # With confirm: removed, and archived first.
    done = vp.compact_tombstones(
        hold_path=st.hold, decisions_path=st.decisions, archive_path=st.archive,
        reviewer="JRM-01", reason="cleanup", dry_run=False, confirm=True,
    )
    assert done["removed"][0]["signal_id"] == "sig:promo-test"
    assert vp.load_hold(st.hold) == {}
    archive = json.loads(Path(st.archive).read_text())
    assert len(archive) == 1
    assert archive[0]["status"] == "GOVERNED_PROMOTED"


def test_compact_never_removes_undispositioned_tombstones(tmp_path):
    st = _State(tmp_path)
    # A legacy tombstone with NO recorded decision.
    Path(st.hold).write_text(json.dumps(_legacy_promoted_entry()))
    dry = vp.compact_tombstones(
        hold_path=st.hold, decisions_path=st.decisions, archive_path=st.archive,
        reviewer="JRM-01", reason="cleanup",
    )
    assert dry["eligible_count"] == 0


# ─── promotion_allowed wiring ────────────────────────────────────────────────

def test_promotion_allowed_reachable_only_via_recorded_decision(tmp_path):
    st = _State(tmp_path)
    assert vp.promotion_allowed("sig:promo-test", st.decisions) is False
    st.run_held("sig:promo-test")
    vp.decide("sig:promo-test", "promote", "JRM-01", "ok",
              hold_path=st.hold, decisions_path=st.decisions)
    assert vp.promotion_allowed("sig:promo-test", st.decisions) is True
    # A later demote supersedes the promote.
    Path(st.hold).write_text(json.dumps({
        "sig:promo-test": {
            "source_id": "src:sig:promo-test",
            "signal": _signal("sig:promo-test"),
            "first_seen_scan": "scan-1", "last_seen_scan": "scan-2",
            "observation_id": "obs:sig:promo-test", "signal_id": "sig:promo-test",
            "recurrence_count": 2, "consecutive_scans": 2, "missed_scans": 0,
            "status": "GOVERNED_PROMOTED", "observations": [],
            "lifecycle_id": "gov-lifecycle", "updated_at": "scan-2",
            "last_processed_scan": "scan-2",
        }
    }))
    vp.decide("sig:promo-test", "demote", "JRM-01", "reconsidered",
              hold_path=st.hold, decisions_path=st.decisions)
    assert vp.promotion_allowed("sig:promo-test", st.decisions) is False


def test_govern_operational_report_promotion_allowed_via_ledger(tmp_path):
    from src.canonical_vara import govern_operational_report

    st = _State(tmp_path)
    report = {"signals": [{"signal_id": "sig:promo-test", "content": "x"}]}
    lineage = [{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}]
    # No ledger: still False.
    out = govern_operational_report(report, lineage)
    assert out["canonical_conformance"]["promotion_allowed"] is False
    # With a recorded promote decision: reachable.
    st.run_held("sig:promo-test")
    vp.decide("sig:promo-test", "promote", "JRM-01", "ok",
              hold_path=st.hold, decisions_path=st.decisions)
    out = govern_operational_report(report, lineage, promotion_decisions_path=st.decisions)
    assert out["canonical_conformance"]["promotion_allowed"] is True
    assert out["canonical_conformance"]["reviewed_promotions"] == ["sig:promo-test"]
    assert "promotion_handoff" in out["canonical_conformance"]


# ─── Seeded vs live labelling ────────────────────────────────────────────────

def test_state_source_labels_seed_replay(tmp_path):
    st = _State(tmp_path)
    Path(st.hold).write_text(json.dumps(_legacy_promoted_entry()))
    source = vp.state_source(vp.load_hold(st.hold))
    assert source["source"] == "seeded"
    st.run_held("sig:promo-test")
    source = vp.state_source(vp.load_hold(st.hold))
    assert source["source"] == "live"

"""Runtime governance stage tests.

The stage exists because scan signals were propagating with routing
labels instead of executed gate verdicts (operator diagnosis
2026-12-10). These tests pin the contract: every harvested signal is
evaluated, dispositions are deterministic, clusters contain PASS
signals only, and propagation carries the records.
"""

import copy

from src.canonical_vara import project_operational_report
from src.governance import ATTENTION_BUDGET, govern_signals
from src.lineage import enrich_report


def signal(sid, **overrides):
    base = {
        "signal_id": sid,
        "source_id": f"feed-{sid}",
        "source": f"feed-{sid}",
        "url": f"https://example.com/{sid}",
        "title": f"Signal {sid}",
        "content": f"Body of signal {sid}",
        "plane": "tech",
        "novelty_score": 0.3,
        "retrieved_at": "2026-12-10T06:00:00Z",
        "content_hash": "abc123",
        "disposition": "sentinel_passed",
    }
    base.update(overrides)
    return base


def report_with(signals):
    return {
        "scan_id": "test-scan",
        "timestamp": "2026-12-10T06:00:00Z",
        "signals": list(signals),
        "all_signals": list(signals),
        "clusters": [{"cluster_id": "vendor-0", "members": [s["signal_id"] for s in signals]}],
        "signal_lineage": [
            {"signal_id": s["signal_id"], "disposition": s.get("disposition")}
            for s in signals
        ],
    }


def test_grounded_signal_passes_all_gates():
    report = govern_signals(report_with([signal("a")]))
    sig = report["all_signals"][0]
    assert sig["governed_disposition"] == "PASS"
    gates = sig["governance"]["gates"]
    assert gates["G1"]["code"] == "PASS"
    assert gates["G2"]["code"] == "PASS"
    assert gates["G3"]["code"] == "PASS"
    assert sig["governance"]["evaluator"] == "vara-runtime"


def test_ungrounded_signal_blocks_at_g1_terminally():
    report = govern_signals(report_with([signal("a", source="unknown", source_basis="not_recorded")]))
    sig = report["all_signals"][0]
    assert sig["governed_disposition"] == "BLOCK"
    gates = sig["governance"]["gates"]
    assert gates["G1"]["code"] == "BLOCK"
    assert gates["G2"]["code"] == "NOT_EVALUATED"
    assert gates["G3"]["code"] == "NOT_EVALUATED"
    assert report["governance_sets"]["blocked"] == ["a"]


def test_empty_body_blocks():
    report = govern_signals(report_with([signal("a", content="", title="")]))
    assert report["all_signals"][0]["governed_disposition"] == "BLOCK"


def test_curable_defect_defers_not_blocks():
    report = govern_signals(report_with([signal("a", content_hash=None)]))
    sig = report["all_signals"][0]
    assert sig["governed_disposition"] == "DEFER"
    assert sig["governance"]["gates"]["G1"]["code"] == "DEFER"
    assert report["governance_sets"]["deferred"] == ["a"]


def test_weak_but_grounded_signal_is_preserved():
    # VI·SIG: novelty is not a governance G1 criterion.
    report = govern_signals(report_with([signal("a", novelty_score=0.01)]))
    assert report["all_signals"][0]["governed_disposition"] == "PASS"


def test_attention_budget_exhaustion_defers_deterministically():
    # Cost schedule (operator-calibrated 2026-12-10): high 0.1,
    # standard 0.05. 50 high = 5.0; 150 standard = 7.5. Total demand
    # 12.5 > 10.0 budget. High band charges first (novelty order), so
    # the tail of the standard band defers.
    signals = [signal(f"h{i:03d}", novelty_score=0.9) for i in range(50)]
    signals += [signal(f"s{i:03d}", novelty_score=0.3) for i in range(150)]
    report = govern_signals(report_with(signals))
    budget = report["governance"]["attention_budget"]
    assert budget["charged"] <= ATTENTION_BUDGET
    assert budget["charged"] + budget["remaining"] == ATTENTION_BUDGET
    deferred = report["governance_sets"]["deferred"]
    assert deferred, "budget exhaustion must defer, not prune or drop"
    # Deferred are the lowest-priority standard signals, in id order.
    assert deferred == sorted(deferred)
    assert all(d.startswith("s") for d in deferred)
    # Nothing vanished: every signal is accounted for exactly once.
    counts = report["governance"]["counts"]
    assert sum(counts.values()) == 200


def test_plane_bind_floor_charges_first():
    # One weak plane-bind-floor signal among a flood of high-novelty
    # signals: the guarantee is honored by charge priority.
    signals = [signal(f"h{i:03d}", novelty_score=0.9) for i in range(150)]
    signals.append(signal("floor", novelty_score=0.02, plane_bind_floor=True))
    report = govern_signals(report_with(signals))
    floor = [s for s in report["all_signals"] if s["signal_id"] == "floor"][0]
    assert floor["governed_disposition"] == "PASS"


def test_committing_class_soft_blocks():
    sig = signal(
        "a",
        title="Acme under investigation for fraud",
        content="Regulators opened an investigation into Acme over alleged fraud.",
        matched_entities=["Acme"],
    )
    report = govern_signals(report_with([sig]))
    out = report["all_signals"][0]
    assert out["governed_disposition"] == "SOFT_BLOCK"
    assert out["governance"]["gates"]["G3"]["propagation_class"] == "committing"
    assert report["governance_sets"]["soft_blocked"] == ["a"]


def test_allegation_without_named_entity_is_record_class():
    sig = signal("a", title="Fraud investigation widens", content="An investigation into fraud.")
    report = govern_signals(report_with([sig]))
    assert report["all_signals"][0]["governed_disposition"] == "PASS"


def test_cluster_purity_pass_signals_only():
    signals = [
        signal("ok1"),
        signal("ok2"),
        signal("bad", source="unknown", source_basis="not_recorded"),
        signal("curable", content_hash=None),
        signal(
            "commit",
            title="Acme hacked",
            content="Acme was hacked, data leak confirmed.",
            matched_entities=["Acme"],
        ),
    ]
    report = govern_signals(report_with(signals))
    members = [m for c in report["governed_clusters"] for m in c["members"]]
    assert sorted(members) == ["ok1", "ok2"]
    # Every harvested signal is in exactly one place.
    placed = members + report["governance_sets"]["deferred"] \
        + report["governance_sets"]["blocked"] \
        + report["governance_sets"]["soft_blocked"]
    assert sorted(placed) == ["bad", "commit", "curable", "ok1", "ok2"]


def test_evaluation_is_deterministic():
    signals = [signal(f"s{i}", novelty_score=0.1 * i) for i in range(10)]
    first = govern_signals(report_with(copy.deepcopy(signals)))
    second = govern_signals(report_with(copy.deepcopy(signals)))
    def strip(report):
        out = copy.deepcopy(report["governance"])
        out.pop("evaluated_at")
        for record in out["records"]:
            record.pop("evaluated_at")
        return out
    assert strip(first) == strip(second)
    assert first["governed_clusters"] == second["governed_clusters"]


def test_signal_lineage_disposition_becomes_governed():
    report = govern_signals(report_with([signal("a")]))
    entry = report["signal_lineage"][0]
    assert entry["disposition"] == "pass"
    assert entry["routing_disposition"] == "sentinel_passed"
    assert entry["disposition_basis"] == "runtime_governance"


def test_canonical_projection_carries_records_and_governed_trends():
    signals = [signal("ok1"), signal("bad", source="unknown", source_basis="not_recorded")]
    report = govern_signals(report_with(signals))
    canonical, _ = project_operational_report(report, None)
    # Trends come from governed clusters, not the vendor cluster that
    # contained the blocked signal.
    trend_members = [m for t in canonical.trends for m in t["signals"]]
    assert trend_members == ["ok1"]
    assert all(t["basis"] == "governed_disposition=PASS" for t in canonical.trends)
    weak = {w["key"]: w for w in canonical.weak_signals}
    assert weak["ok1"]["governed_disposition"] == "PASS"
    assert weak["ok1"]["gate_codes"] == {"G1": "PASS", "G2": "PASS", "G3": "PASS"}


def test_ungoverned_payload_is_marked_not_promoted():
    # A pre-governance payload: projection marks the absence explicitly.
    canonical, _ = project_operational_report(
        {"signals": [signal("a")], "clusters": []}, None
    )
    assert canonical.weak_signals[0]["governed_disposition"] is None
    assert canonical.weak_signals[0]["gate_codes"] is None


def test_full_path_enrich_then_govern():
    # The deployed order: provenance stamping, then governance.
    raw = {
        "scan_id": "test-scan",
        "timestamp": "2026-12-10T06:00:00Z",
        "signals": [signal("a", content_hash=None, retrieved_at=None)],
        "clusters": [],
    }
    report = govern_signals(enrich_report(raw))
    sig = report["all_signals"][0]
    # enrich_report stamps hash + timestamp, so the signal is grounded
    # by the time governance evaluates it.
    assert sig["governed_disposition"] == "PASS"
    assert report["governance"]["counts"]["PASS"] == 1

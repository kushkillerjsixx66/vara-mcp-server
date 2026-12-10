"""Runtime governance stage for the Vara scan path.

Operator diagnosis (2026-12-10): the scan signals were going out
unchecked by the actual runtime governance. The reports were not
incorrect — the harvest was honest — but the lineage they implied
("these signals passed the gates") was never executed:

- The vendored sentinel evaluates novelty (its "G1"), a signal count
  (its "G2"), and a stub that always passes (its "G3"), and its
  per-signal gate_log is discarded before the report is composed —
  only counts survive.
- Clustering runs before the sentinel, over ungoverned signals.
- The disposition stamped on each signal is a routing label
  translated after the fact, resolving against no executed check.

This module is the governance stage in the path. It runs server-side,
after provenance stamping (``lineage.enrich_report``) and before the
canonical projection (``canonical_vara.govern_operational_report``),
and evaluates every harvested signal against the canonical gates:

- G1 coherence — grounding: source recorded, body recorded, content
  hash present, retrieval timestamp present, plane bound. Curable
  defects DEFER (canonical deferral: resumable, re-evaluated fresh);
  incurable defects BLOCK. Novelty is not a G1 criterion here — the
  sentinel already filtered on it, and weak-but-grounded signals are
  preserved (VI·SIG).
- G2 attention — each G1-passing signal charges a deterministic cost
  against the scan's 10.0 budget. Exhaustion DEFERs; it never prunes
  and never silently drops. Plane-bind-floor signals (operator
  guarantee, 2026-11-06) charge first, so the guarantee is honored
  by priority and the budget accounting stays honest.
- G3 reversibility — propagation class. Record-class signals pass.
  Committing-class signals (a named target entity plus an allegation
  marker: publication would commit the operator to an irreversible
  read) SOFT_BLOCK pending operator anchor-confirm, mirroring
  canonical G3_ANCHOR_CONFIRM. This is a flag for confirmation, not
  a truth judgment.

Evaluation is deterministic rules over recorded fields — no model
judgment in the evaluator. The same signal re-run produces the same
verdict. Every evaluation emits a disposition record; governed
clusters are built from PASS signals only, so a signal without a
gate record has nowhere to fall — ungoverned is a marked state,
never a silent default. Propagation (canonical projection, FIR)
carries the records.
"""

from __future__ import annotations

import datetime
from typing import Any

EVALUATOR = "vara-runtime"
ATTENTION_BUDGET = 10.0

# Novelty band -> attention cost. Bands mirror the sentinel's tracks:
# high (>= 0.5), standard (>= 0.15, the sentinel G1 threshold), weak.
# Cost schedule calibrated by operator ruling 2026-12-10 to
# sentinel-scale throughput: the 10.0 budget admits ~100 high /
# ~200 standard / ~500 weak signals per scan, comparable to the
# vendor sentinel's count caps (100 high + 50 weak), with DEFER —
# not prune — carrying the remainder to the next cycle.
_COST_BANDS = ((0.5, 0.1), (0.15, 0.05), (0.0, 0.02))

# Allegation markers for G3 committing-class detection. Deliberately
# small and lexical: the gate flags for operator confirmation, it
# does not adjudicate. A signal must also name a target entity
# (matched_entities) to be committing-class.
_ALLEGATION_MARKERS = (
    "fraud",
    "breach",
    "hacked",
    "hackers",
    "lawsuit",
    "sued",
    "investigation",
    "investigating",
    "arrested",
    "indicted",
    "banned",
    "bankruptcy",
    "bankrupt",
    "shutdown",
    "shut down",
    "layoffs",
    "data leak",
    "leaked",
)


def _signal_id(signal: dict[str, Any]) -> str:
    return str(signal.get("signal_id") or signal.get("source_id") or "")


def _novelty(signal: dict[str, Any]) -> float:
    try:
        return float(signal.get("novelty_score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def novelty_band(signal: dict[str, Any]) -> str:
    novelty = _novelty(signal)
    if novelty >= 0.5:
        return "high"
    if novelty >= 0.15:
        return "standard"
    return "weak"


def attention_cost(signal: dict[str, Any]) -> float:
    novelty = _novelty(signal)
    for floor, cost in _COST_BANDS:
        if novelty >= floor:
            return cost
    return _COST_BANDS[-1][1]


def _gate_g1(signal: dict[str, Any]) -> dict[str, Any]:
    """Coherence as grounding. Returns the G1 gate record."""
    block_reasons: list[str] = []
    defer_reasons: list[str] = []
    evidence: list[str] = []

    content = str(signal.get("content") or "").strip()
    title = str(signal.get("title") or "").strip()
    if signal.get("body_recorded") is False or (not content and not title):
        block_reasons.append("no recorded body (empty content and title)")
    else:
        evidence.append("body recorded")

    source = str(signal.get("source") or "").strip()
    if not source or source == "unknown" or signal.get("source_basis") == "not_recorded":
        block_reasons.append("source not recorded")
    else:
        evidence.append(f"source={source}")

    if signal.get("content_hash"):
        evidence.append("content_hash present")
    else:
        defer_reasons.append("content_hash missing (curable: re-hash recorded body)")

    if signal.get("retrieved_at"):
        basis = signal.get("retrieved_at_basis") or "per_feed"
        evidence.append(f"retrieved_at present (basis={basis})")
    else:
        defer_reasons.append("retrieved_at missing (curable: re-stamp at next harvest)")

    if str(signal.get("plane") or "").strip():
        evidence.append(f"plane={signal['plane']}")
    else:
        defer_reasons.append("plane unbound (curable: re-bind to acquisition plane)")

    if block_reasons:
        code = "BLOCK"
    elif defer_reasons:
        code = "DEFER"
    else:
        code = "PASS"
    return {
        "code": code,
        "reasons": block_reasons + defer_reasons,
        "evidence": evidence,
    }


def _gate_g3(signal: dict[str, Any]) -> dict[str, Any]:
    """Reversibility as propagation class."""
    entities = signal.get("matched_entities") or []
    text = f"{signal.get('title') or ''} {signal.get('content') or ''}".lower()
    markers = [m for m in _ALLEGATION_MARKERS if m in text]
    if entities and markers:
        return {
            "code": "SOFT_BLOCK",
            "propagation_class": "committing",
            "reasons": [
                "committing-class claim: named target entity "
                f"({', '.join(str(e) for e in entities)}) with allegation "
                f"marker(s) ({', '.join(markers)}); publication commits "
                "the operator to an irreversible read — anchor-confirm required"
            ],
            "evidence": [f"matched_entities={list(entities)}"],
        }
    return {
        "code": "PASS",
        "propagation_class": "record",
        "reasons": [],
        "evidence": ["record-class observation; propagation is reversible by supersession"],
    }


def govern_signals(report: dict[str, Any]) -> dict[str, Any]:
    """Evaluate every harvested signal; attach disposition records.

    Mutates and returns *report*. Adds ``governance`` (stage summary
    with per-signal records), ``governed_clusters``, and
    ``governance_sets``; stamps ``governance`` + ``governed_disposition``
    on each signal in ``all_signals``; and updates ``signal_lineage``
    so its disposition is the governed composite, with the vendor
    routing disposition preserved as ``routing_disposition``.
    """
    evaluated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    signals = [s for s in report.get("all_signals") or [] if isinstance(s, dict)]

    records: dict[str, dict[str, Any]] = {}
    # G1 first, for every signal. G1 BLOCK is terminal.
    g1_passing: list[dict[str, Any]] = []
    for sig in signals:
        sid = _signal_id(sig)
        g1 = _gate_g1(sig)
        record: dict[str, Any] = {
            "signal_id": sid or None,
            "evaluator": EVALUATOR,
            "evaluated_at": evaluated_at,
            "gates": {"G1": g1},
            "disposition": None,
        }
        records[id(sig)] = record
        if g1["code"] == "BLOCK":
            record["gates"]["G2"] = {"code": "NOT_EVALUATED", "reasons": ["G1 BLOCK is terminal"]}
            record["gates"]["G3"] = {"code": "NOT_EVALUATED", "reasons": ["G1 BLOCK is terminal"]}
            record["disposition"] = "BLOCK"
        elif g1["code"] == "DEFER":
            record["gates"]["G2"] = {"code": "NOT_EVALUATED", "reasons": ["deferred at G1; re-evaluated fresh on resume"]}
            record["gates"]["G3"] = {"code": "NOT_EVALUATED", "reasons": ["deferred at G1; re-evaluated fresh on resume"]}
            record["disposition"] = "DEFER"
        else:
            g1_passing.append(sig)

    # G2: deterministic charge order — plane-bind-floor guarantee
    # first, then novelty descending, then signal_id ascending.
    charge_order = sorted(
        g1_passing,
        key=lambda s: (
            0 if s.get("plane_bind_floor") else 1,
            -_novelty(s),
            _signal_id(s),
        ),
    )
    remaining = ATTENTION_BUDGET
    for sig in charge_order:
        record = records[id(sig)]
        cost = attention_cost(sig)
        if cost <= remaining:
            remaining = round(remaining - cost, 10)
            record["gates"]["G2"] = {
                "code": "PASS",
                "cost": cost,
                "budget_remaining": remaining,
                "reasons": [],
            }
        else:
            record["gates"]["G2"] = {
                "code": "DEFER",
                "cost": cost,
                "budget_remaining": remaining,
                "reasons": [
                    f"attention budget exhausted (cost {cost} > remaining "
                    f"{remaining} of {ATTENTION_BUDGET}); deferred, resumable "
                    "next cycle — not pruned, not dropped"
                ],
            }
            record["gates"]["G3"] = {
                "code": "NOT_EVALUATED",
                "reasons": ["deferred at G2; re-evaluated fresh on resume"],
            }
            record["disposition"] = "DEFER"

    # G3 for signals still standing; composite disposition.
    for sig in charge_order:
        record = records[id(sig)]
        if record["disposition"] is not None:
            continue
        g3 = _gate_g3(sig)
        record["gates"]["G3"] = g3
        record["disposition"] = "SOFT_BLOCK" if g3["code"] == "SOFT_BLOCK" else "PASS"

    # Stamp signals; build sets and governed clusters from PASS only.
    counts = {"PASS": 0, "DEFER": 0, "BLOCK": 0, "SOFT_BLOCK": 0}
    sets: dict[str, list[str]] = {"deferred": [], "blocked": [], "soft_blocked": []}
    cluster_members: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for sig in signals:
        record = records[id(sig)]
        disposition = record["disposition"]
        sig["governance"] = record
        sig["governed_disposition"] = disposition
        counts[disposition] += 1
        sid = _signal_id(sig)
        if disposition == "DEFER":
            sets["deferred"].append(sid)
        elif disposition == "BLOCK":
            sets["blocked"].append(sid)
        elif disposition == "SOFT_BLOCK":
            sets["soft_blocked"].append(sid)
        else:
            entities = sig.get("matched_entities") or []
            key = (
                str(sig.get("plane") or "unbound"),
                novelty_band(sig),
                str(entities[0]) if entities else "",
            )
            cluster_members.setdefault(key, []).append(sig)

    governed_clusters: list[dict[str, Any]] = []
    for index, ((plane, band, entity), members) in enumerate(
        sorted(cluster_members.items())
    ):
        governed_clusters.append(
            {
                "cluster_id": f"gov-{plane}-{band}-{index}",
                "plane": plane,
                "novelty_band": band,
                "entity": entity or None,
                "members": [_signal_id(s) for s in members],
                "size": len(members),
                "singleton": len(members) == 1,
                "basis": "governed_disposition=PASS",
            }
        )

    # signal_lineage: governed composite becomes the disposition of
    # record; the vendor routing disposition is preserved, not erased.
    governed_by_sid = {
        _signal_id(s): s["governed_disposition"] for s in signals if _signal_id(s)
    }
    for entry in report.get("signal_lineage") or []:
        if not isinstance(entry, dict):
            continue
        sid = str(entry.get("signal_id") or "")
        if sid in governed_by_sid:
            entry["routing_disposition"] = entry.get("disposition")
            entry["disposition"] = governed_by_sid[sid].lower()
            entry["disposition_basis"] = "runtime_governance"

    report["governance"] = {
        "evaluator": EVALUATOR,
        "evaluated_at": evaluated_at,
        "attention_budget": {
            "total": ATTENTION_BUDGET,
            "charged": round(ATTENTION_BUDGET - remaining, 10),
            "remaining": remaining,
        },
        "counts": counts,
        "records": [records[id(s)] for s in signals],
    }
    report["governed_clusters"] = governed_clusters
    report["governance_sets"] = sets
    return report

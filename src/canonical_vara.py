"""Canonical Vara conformance adapter for the MCP operational scan.

The MCP deployment is a portal into Vara, not a second Vault implementation.
This module projects the operational scan into the canonical VaraScanResult
shape and applies the canonical integrity/promotion rules. It emits a
canonical promotion event for the governed Vault pipeline; it does not write
a local pseudo-Vault.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


REQUIRED_LINEAGE = ("seq", "operator_id", "role", "altitude")

# Canonical Vara domain taxonomy. Operational planes are acquisition labels;
# these are the domains consumed by the canonical dispatcher/DIP pipeline.
PLANE_TO_CANONICAL_DOMAINS: dict[str, tuple[str, ...]] = {
    "tech": ("ECON", "INDUSTRIAL"),
    "scientific": ("ECON", "INDUSTRIAL"),
    "adjacent_possible": ("ECON", "INDUSTRIAL"),
    "economic": ("ECON",),
    "geopolitical": ("GEOPOL", "WORLDPOL"),
    "social": ("WORLDPOL",),
    "persons": ("WORLDPOL",),
    "dark": ("CRYPTO",),
}
CANONICAL_DOMAIN_FALLBACK = "ECON"


class CanonicalVaraSupervisorAdapter:
    """Contract adapter for the canonical Vara → EpistemicBus boundary.

    This is deliberately not a second Vara supervisor. It mirrors the
    canonical supervisor's externally visible context contract so the MCP
    can act as a portal into Vara without inventing an independent runtime.
    The canonical Vault remains authoritative for supervisor execution.
    """

    def __init__(self, event_queue: Any | None = None) -> None:
        self._event_queue = event_queue
        self._seq = 0

    def build_context(
        self,
        identity: dict[str, Any],
        runtime_state: dict[str, Any],
    ) -> dict[str, Any]:
        self._seq += 1
        lineage = [{
            "seq": self._seq,
            "operator_id": identity.get("operator_id"),
            "role": identity.get("role"),
            "altitude": runtime_state.get("altitude"),
        }]
        return {
            "identity": identity,
            "runtime": runtime_state,
            "lineage": lineage,
            "canonical_authority": False,
            "derived_context": True,
        }

    def emit(self, context: dict[str, Any]) -> dict[str, Any]:
        event = {
            "type": "epistemic_state",
            "source": "vara",
            "payload": context,
        }
        if self._event_queue is not None:
            self._event_queue.put(event)
        return event



def canonical_domains_for_plane(plane: str | None) -> tuple[str, ...]:
    """Map an operational Vara plane to canonical dispatcher domains."""
    return PLANE_TO_CANONICAL_DOMAINS.get(
        (plane or "").strip().lower(),
        (CANONICAL_DOMAIN_FALLBACK,),
    )


@dataclass
class CanonicalVaraScanResult:
    weak_signals: list[dict[str, Any]]
    trends: list[dict[str, Any]]
    anomalies: list[dict[str, Any]]
    unspecified: list[str]
    lineage: list[dict[str, Any]]
    # Structural caller-supplied lineage is not proof of trusted authority.
    lineage_verified: bool = False


class CanonicalVaraIntegrity:
    """Mirror the canonical VaultScanIntegrity contract."""

    def validate(self, scan: CanonicalVaraScanResult) -> tuple[bool, list[str]]:
        errors: list[str] = []

        if not scan.lineage:
            errors.append("lineage is required for canonical Vara status")

        for index, entry in enumerate(scan.lineage):
            missing = [key for key in REQUIRED_LINEAGE if key not in entry]
            if missing:
                errors.append(f"lineage[{index}] missing: {','.join(missing)}")

        for index, signal in enumerate(scan.weak_signals):
            if not signal.get("key") or not signal.get("description"):
                errors.append(f"weak_signals[{index}] missing key/description")
            if "evidence" not in signal:
                errors.append(f"weak_signals[{index}] missing evidence")

        for index, anomaly in enumerate(scan.anomalies):
            if not anomaly.get("field") or "value" not in anomaly or anomaly.get("reason") is None:
                errors.append(f"anomalies[{index}] missing field/value/reason")

        return not errors, errors


class CanonicalVaraPromoter:
    """Mirror the canonical VaultScanPromoter contract."""

    def should_promote(self, scan: CanonicalVaraScanResult) -> bool:
        if not scan.lineage or not scan.lineage_verified:
            return False
        if scan.weak_signals or scan.anomalies:
            return True
        return False


def _signal_to_weak(signal: dict[str, Any], index: int) -> dict[str, Any]:
    key = str(signal.get("signal_id") or signal.get("source_id") or f"signal-{index}")
    description = str(
        signal.get("content") or signal.get("title") or "Operational Vara signal"
    )
    evidence = (
        signal.get("source_url")
        or signal.get("source_id")
        or signal.get("observation_id")
        or ""
    )
    weak = {
        "key": key,
        "description": description,
        "evidence": evidence,
        "canonical_domains": list(canonical_domains_for_plane(signal.get("plane"))),
    }
    # Propagation carries the gate record: when the runtime governance
    # stage evaluated this signal, its disposition and per-gate codes
    # travel with the canonical projection. Absence is explicit —
    # an ungoverned signal is marked, never silently promoted.
    governance = signal.get("governance")
    if isinstance(governance, dict):
        weak["governed_disposition"] = signal.get("governed_disposition")
        weak["gate_codes"] = {
            gate: (record or {}).get("code")
            for gate, record in (governance.get("gates") or {}).items()
        }
        weak["evaluator"] = governance.get("evaluator")
    else:
        weak["governed_disposition"] = None
        weak["gate_codes"] = None
        weak["evaluator"] = None
    return weak


def project_operational_report(
    report: dict[str, Any],
    lineage: list[dict[str, Any]] | None,
) -> tuple[CanonicalVaraScanResult, list[str]]:
    """Project operational output into the canonical VaraScanResult shape."""
    signals = report.get("signals") or []
    canonical = CanonicalVaraScanResult(
        weak_signals=[
            _signal_to_weak(signal, index)
            for index, signal in enumerate(signals)
            if isinstance(signal, dict)
        ],
        # Trends are the governed clusters when the runtime governance
        # stage ran (PASS signals only, sorted by disposition record).
        # Vendor similarity clusters remain in the report for instrument
        # comparison; they are not the output of record. Payloads from
        # before the governance stage fall back to vendor clusters.
        trends=[
            {
                "name": cluster.get("cluster_id") or f"cluster-{index}",
                "signals": cluster.get("members") or cluster.get("signal_ids") or [],
                "basis": cluster.get("basis") or "vendor_similarity",
            }
            for index, cluster in enumerate(
                report.get("governed_clusters")
                if report.get("governed_clusters") is not None
                else report.get("clusters") or []
            )
            if isinstance(cluster, dict)
        ],
        anomalies=[],
        unspecified=[
            "operational scan returned null result"
        ] if report.get("null_result") else [],
        lineage=list(lineage or []),
        # No trusted canonical lineage verifier is connected to this MCP path.
        lineage_verified=False,
    )
    return canonical, []


def govern_operational_report(
    report: dict[str, Any],
    lineage: list[dict[str, Any]] | None,
    store_root: str | None = None,
    promotion_decisions_path: str | None = None,
) -> dict[str, Any]:
    """Apply canonical integrity/promotion semantics without local Vault writes.

    store_root is retained as a compatibility argument for the current MCP
    call path. It is intentionally ignored. Canonical persistence belongs
    to the governed Vault scan pipeline.

    promotion_decisions_path, when supplied, points at the governed
    promotion decision ledger (src/veil_promotion.py). promotion_allowed
    is then a REAL check, reachable only through a recorded governed
    promote decision for a signal in this report — never hardcoded.
    Without a ledger path it stays False, as before.
    """
    del store_root

    canonical, _ = project_operational_report(report, lineage)
    valid, errors = CanonicalVaraIntegrity().validate(canonical)
    # Promotion is allowed only for signals with a recorded governed
    # promote decision (operator ruling 2026-12-12, evidence-only Veil
    # rule). Lineage must be present and integrity valid; lineage is
    # still never marked verified by this path (no trusted verifier is
    # connected), so a handoff records eligibility, never execution.
    reviewed_promotions: list[str] = []
    if promotion_decisions_path:
        try:
            from .veil_promotion import promotion_allowed as _promotion_allowed

            reviewed_promotions = [
                str(signal.get("key") or "")
                for signal in canonical.weak_signals
                if _promotion_allowed(signal.get("key") or "", promotion_decisions_path)
            ]
        except Exception:
            reviewed_promotions = []
    promotion_allowed = bool(valid and canonical.lineage and reviewed_promotions)
    promotion_blockers: list[str] = []
    if not canonical.lineage:
        promotion_blockers.append("caller-supplied lineage is missing")
    elif not canonical.lineage_verified:
        promotion_blockers.append(
            "trusted canonical lineage verifier is unavailable; caller-supplied fields do not prove authority"
        )
    if canonical.lineage and valid and not reviewed_promotions:
        promotion_blockers.append(
            "no recorded governed promote decision exists for any signal in this report "
            "(promotion requires an explicit decision via the Veil review queue)"
        )

    result = dict(report)
    result["canonical"] = {
        "weak_signals": canonical.weak_signals,
        "trends": canonical.trends,
        "anomalies": canonical.anomalies,
        "unspecified": canonical.unspecified,
        "lineage": canonical.lineage,
    }
    result["canonical_conformance"] = {
        "lineage_present": bool(canonical.lineage),
        "lineage_verified": canonical.lineage_verified,
        "integrity_valid": valid,
        "promotion_allowed": promotion_allowed,
        "reviewed_promotions": reviewed_promotions,
        "errors": errors,
        "promotion_blockers": promotion_blockers,
    }

    if promotion_allowed:
        result["canonical_conformance"]["promotion_handoff"] = {
            "type": "vault_promotion_request",
            "source": "vara_scan_pipeline",
            "target": "canonical_vault_pipeline",
            "status": "eligible_not_executed",
            "authority": "canonical_vault",
            "execution": {
                "requested": False,
                "executed": False,
                "committed": False,
            },
            "reason": (
                "Public Vara MCP may declare canonical promotion eligibility "
                "and carry the canonical payload, but it is not the canonical "
                "Vault pipeline and does not execute or commit promotion."
            ),
            "payload": {
                "lineage": canonical.lineage,
                "scan": result["canonical"],
            },
            "dispatch": "canonical_vault_pipeline_required",
        }

    return result

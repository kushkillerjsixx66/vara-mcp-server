from src.canonical_vara import (
    CanonicalVaraIntegrity,
    CanonicalVaraPromoter,
    project_operational_report,
)


def test_missing_lineage_is_not_canonical():
    result, _ = project_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        None,
    )
    valid, errors = CanonicalVaraIntegrity().validate(result)

    assert valid is False
    assert any("lineage" in error for error in errors)
    assert CanonicalVaraPromoter().should_promote(result) is False


def test_structurally_valid_lineage_does_not_prove_authority_or_allow_promotion():
    result, _ = project_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )
    valid, errors = CanonicalVaraIntegrity().validate(result)

    assert valid is True
    assert errors == []
    assert result.lineage_verified is False
    assert CanonicalVaraPromoter().should_promote(result) is False


def test_lineage_is_preserved_exactly():
    lineage = [{"seq": "7", "operator_id": "JRM-01", "role": "operator", "altitude": "A2", "extra": "preserve"}]
    result, _ = project_operational_report({"signals": []}, lineage)

    assert result.lineage == lineage


def test_governance_blocks_promotion_without_trusted_lineage_verifier():
    from src.canonical_vara import govern_operational_report

    result = govern_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "002", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    conformance = result["canonical_conformance"]
    assert conformance["integrity_valid"] is True
    assert conformance["lineage_present"] is True
    assert conformance["lineage_verified"] is False
    assert conformance["promotion_allowed"] is False
    assert "promotion_handoff" not in conformance
    assert any("trusted canonical lineage verifier is unavailable" in item for item in conformance["promotion_blockers"])
    assert "promotion_path" not in conformance


def test_integrity_matches_canonical_anomaly_contract():
    from src.canonical_vara import CanonicalVaraScanResult

    scan = CanonicalVaraScanResult(
        weak_signals=[],
        trends=[],
        anomalies=[{"field": "novelty", "reason": "drift"}],
        unspecified=[],
        lineage=[{"seq": "003", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    valid, errors = CanonicalVaraIntegrity().validate(scan)
    assert valid is False
    assert any("field/value/reason" in error for error in errors)


def test_operational_planes_map_to_canonical_domains():
    from src.canonical_vara import canonical_domains_for_plane, project_operational_report

    assert canonical_domains_for_plane("tech") == ("ECON", "INDUSTRIAL")
    assert canonical_domains_for_plane("geopolitical") == ("GEOPOL", "WORLDPOL")
    assert canonical_domains_for_plane("dark") == ("CRYPTO",)
    assert canonical_domains_for_plane("unknown") == ("ECON",)

    result, _ = project_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x", "plane": "geopolitical"}]},
        [{"seq": "004", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )
    assert result.weak_signals[0]["canonical_domains"] == ["GEOPOL", "WORLDPOL"]



def test_supervisor_adapter_derives_canonical_lineage_and_event():
    from src.canonical_vara import CanonicalVaraSupervisorAdapter

    adapter = CanonicalVaraSupervisorAdapter()
    context = adapter.build_context(
        {"operator_id": "JRM-01", "role": "operator"},
        {"altitude": "A2", "state": "ACTIVE"},
    )

    assert context["identity"]["operator_id"] == "JRM-01"
    assert context["runtime"]["altitude"] == "A2"
    assert context["lineage"] == [
        {"seq": 1, "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}
    ]
    assert context["canonical_authority"] is False
    assert context["derived_context"] is True

    event = adapter.emit(context)
    assert event["type"] == "epistemic_state"
    assert event["source"] == "vara"
    assert event["payload"] == context


def test_supervisor_adapter_does_not_replace_canonical_authority():
    from src.canonical_vara import CanonicalVaraSupervisorAdapter

    assert "Vault" in (CanonicalVaraSupervisorAdapter.__doc__ or "")



def test_operational_scan_cannot_call_independent_vault_writer():
    from pathlib import Path
    source = Path("vendor/vara/vara_scan.py").read_text(encoding="utf-8")
    assert "route_signals(" not in source
    assert "commit_to_vault(" not in source


def test_veil_vendor_has_no_vault_commit_function():
    from pathlib import Path
    source = Path("vendor/vara/vara_veil_vault.py").read_text(encoding="utf-8")
    assert "def commit_to_vault" not in source
    assert "def route_signals" not in source


def test_canonical_veil_requires_sovereignty_and_altitude():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    valid, errors = CanonicalVeilBoundaryAdapter().validate(
        {"operator_id": "JRM-01", "role": "operator"},
        {"state": "ACTIVE"},
    )

    assert valid is False
    assert "identity missing: sovereignty" in errors
    assert "runtime_state missing: altitude" in errors


# Canonical boundary regression: Veil validates context but does not emit events.
def test_canonical_veil_preserves_supplied_boundary_context():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    context = CanonicalVeilBoundaryAdapter().context(
        {"operator_id": "JRM-01", "role": "operator", "sovereignty": "operator"},
        {"altitude": "A2", "state": "ACTIVE"},
        lineage=[{"seq": 7, "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    assert context["authority"] == "canonical_veil"
    assert context["adapter_only"] is True
    assert context["identity"]["operator_id"] == "JRM-01"
    assert context["runtime"]["altitude"] == "A2"
    assert context["lineage"] == [
        {"seq": 7, "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}
    ]


def test_canonical_veil_is_adapter_not_authority():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    projected = CanonicalVeilBoundaryAdapter().project(
        {"operator_id": "JRM-01", "role": "operator", "sovereignty": "operator"},
        {"altitude": "A2"},
    )

    assert projected["authority"] == "canonical_veil"
    assert projected["adapter_only"] is True

def test_canonical_veil_adapter_does_not_emit_events():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    adapter = CanonicalVeilBoundaryAdapter()
    assert not hasattr(adapter, "events")


def test_canonical_veil_context_preserves_supplied_sequence():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    context = CanonicalVeilBoundaryAdapter().context(
        {"operator_id": "JRM-01", "role": "operator", "sovereignty": "operator"},
        {"altitude": "A2", "state": "ACTIVE"},
        lineage=[{"seq": 7, "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    assert context["authority"] == "canonical_veil"
    assert context["adapter_only"] is True
    assert context["lineage"] == [
        {"seq": 7, "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}
    ]


def test_mcp_does_not_derive_authoritative_lineage():
    from pathlib import Path

    source = Path("src/tools.py").read_text(encoding="utf-8")
    assert 'CanonicalVaraSupervisorAdapter().build_context' not in source


def test_missing_lineage_blocks_epistemic_state_emission_path():
    from pathlib import Path

    source = Path("src/tools.py").read_text(encoding="utf-8")
    assert "if valid and lineage:" in source
    assert "caller-supplied canonical lineage is required" in source


def test_veil_context_does_not_invent_lineage():
    from src.canonical_veil import CanonicalVeilBoundaryAdapter

    context = CanonicalVeilBoundaryAdapter().context(
        {"operator_id": "JRM-01", "role": "operator", "sovereignty": "operator"},
        {"altitude": "A2", "state": "ACTIVE"},
    )

    assert context["lineage"] == []



def test_public_mcp_never_claims_vault_promotion_execution():
    from src.canonical_vara import govern_operational_report

    result = govern_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "005", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    conformance = result["canonical_conformance"]
    assert conformance["promotion_allowed"] is False
    assert "promotion_handoff" not in conformance
    assert any("trusted canonical lineage verifier is unavailable" in item for item in conformance["promotion_blockers"])



def test_lineage_with_empty_required_values_fails_integrity():
    from src.canonical_vara import CanonicalVaraScanResult

    scan = CanonicalVaraScanResult(
        weak_signals=[],
        trends=[],
        anomalies=[],
        unspecified=[],
        lineage=[{"seq": 1, "operator_id": "", "role": "operator", "altitude": "A2"}],
    )

    valid, errors = CanonicalVaraIntegrity().validate(scan)
    assert valid is False
    assert any("lineage[0] empty: operator_id" in error for error in errors)
    assert CanonicalVaraPromoter().should_promote(scan) is False


def test_preliminary_fir_never_claims_canonical_promotion_without_lineage():
    from src.tools import _render_fir_from_report

    report = {
        "scan_id": "12345678-1234-5678-1234-567812345678",
        "timestamp": "2026-10-19T00:00:00Z",
        "scan_label": "test-lineage",
        "active_planes": ["tech"],
        "signals": [{"title": "test signal", "plane": "tech", "novelty_score": 0.2}],
        "canonical_conformance": {
            "lineage_present": False,
            "integrity_valid": False,
            "promotion_allowed": False,
            "errors": ["lineage is required for canonical Vara status"],
        },
    }

    fir = _render_fir_from_report(report, {})
    assert "FIR-PRELIM-12345678" in fir
    assert "FIR-XXX" not in fir
    assert "Caller-supplied lineage: MISSING" in fir
    assert "Integrity validation: INVALID" in fir
    assert "Promotion eligibility: BLOCKED" in fir
    assert "INTEGRITY ERROR: lineage is required for canonical Vara status" in fir
    assert "NOT COMPUTED" in fir



def test_fir_marks_present_but_unverified_lineage_as_blocked():
    from src.tools import _render_fir_from_report

    fir = _render_fir_from_report({
        "scan_id": "87654321-0000-0000-0000-000000000000",
        "signals": [{"title": "signal", "plane": "tech", "novelty_score": 0.2}],
        "canonical_conformance": {
            "lineage_present": True,
            "lineage_verified": False,
            "integrity_valid": True,
            "promotion_allowed": False,
            "errors": [],
            "promotion_blockers": ["trusted canonical lineage verifier is unavailable; caller-supplied fields do not prove authority"],
        },
    }, {})
    assert "Caller-supplied lineage: PRESENT / UNVERIFIED" in fir
    assert "Integrity validation: VALID" in fir
    assert "Promotion eligibility: BLOCKED" in fir
    assert "PROMOTION BLOCKER: trusted canonical lineage verifier is unavailable" in fir



def test_malformed_lineage_entry_fails_closed_without_exception():
    from src.canonical_vara import CanonicalVaraScanResult

    scan = CanonicalVaraScanResult(
        weak_signals=[], trends=[], anomalies=[], unspecified=[], lineage=[None]
    )
    valid, errors = CanonicalVaraIntegrity().validate(scan)
    assert valid is False
    assert errors == ["lineage[0] must be an object"]
    assert CanonicalVaraPromoter().should_promote(scan) is False



def test_legacy_archived_report_cannot_claim_promotion_without_verification():
    from src.tools import _render_fir_from_report

    fir = _render_fir_from_report({
        "scan_id": "legacy-12345678",
        "canonical_conformance": {
            "lineage_present": True,
            "integrity_valid": True,
            "promotion_allowed": True,
            # Historical reports may omit lineage_verified entirely.
        },
    }, {})

    assert "Caller-supplied lineage: PRESENT / UNVERIFIED" in fir
    assert "Promotion eligibility: BLOCKED" in fir
    assert "ELIGIBLE (NOT EXECUTED)" not in fir


def test_fir_eligibility_requires_explicit_verified_lineage():
    from src.tools import _render_fir_from_report

    verified = _render_fir_from_report({
        "scan_id": "verified-12345678",
        "canonical_conformance": {
            "lineage_present": True,
            "lineage_verified": True,
            "integrity_valid": True,
            "promotion_allowed": True,
        },
    }, {})
    unverified = _render_fir_from_report({
        "scan_id": "unverified-12345678",
        "canonical_conformance": {
            "lineage_present": True,
            "lineage_verified": False,
            "integrity_valid": True,
            "promotion_allowed": True,
        },
    }, {})

    assert "Promotion eligibility: ELIGIBLE (NOT EXECUTED)" in verified
    assert "Promotion eligibility: BLOCKED" in unverified

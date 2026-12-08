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


def test_valid_lineage_allows_deterministic_promotion():
    result, _ = project_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )
    valid, errors = CanonicalVaraIntegrity().validate(result)

    assert valid is True
    assert errors == []
    # Structural validity is not trusted authority provenance.
    assert result.lineage_verified is False
    assert CanonicalVaraPromoter().should_promote(result) is False


def test_lineage_is_preserved_exactly():
    lineage = [{"seq": "7", "operator_id": "JRM-01", "role": "operator", "altitude": "A2", "extra": "preserve"}]
    result, _ = project_operational_report({"signals": []}, lineage)

    assert result.lineage == lineage


def test_governance_emits_canonical_pipeline_event_without_local_persistence():
    from src.canonical_vara import govern_operational_report

    result = govern_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "002", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    conformance = result["canonical_conformance"]
    assert conformance["promotion_allowed"] is True
    handoff = conformance["promotion_handoff"]
    assert handoff["type"] == "vault_promotion_request"
    assert handoff["source"] == "vara_scan_pipeline"
    assert handoff["target"] == "canonical_vault_pipeline"
    assert handoff["status"] == "eligible_not_executed"
    assert handoff["authority"] == "canonical_vault"
    assert handoff["execution"] == {
        "requested": False,
        "executed": False,
        "committed": False,
    }
    assert handoff["dispatch"] == "canonical_vault_pipeline_required"
    assert handoff["payload"]["lineage"] == [
        {"seq": "002", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}
    ]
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

    handoff = result["canonical_conformance"]["promotion_handoff"]
    assert handoff["status"] == "eligible_not_executed"
    assert handoff["execution"]["executed"] is False
    assert handoff["execution"]["committed"] is False
    assert "promoted" not in handoff["status"]



def test_operational_lineage_is_never_marked_verified_without_trusted_provider():
    from src.canonical_vara import govern_operational_report

    result = govern_operational_report(
        {"signals": [{"signal_id": "s1", "content": "x"}]},
        [{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )

    conformance = result["canonical_conformance"]
    assert conformance["lineage_present"] is True
    assert conformance["lineage_verified"] is False
    assert conformance["promotion_allowed"] is False
    assert any("trusted canonical lineage verifier" in item for item in conformance["promotion_blockers"])
    assert "promotion_handoff" not in conformance


def test_promoter_requires_explicit_verified_lineage_flag():
    from src.canonical_vara import CanonicalVaraScanResult

    unverified = CanonicalVaraScanResult(
        weak_signals=[{"key": "s1", "description": "signal", "evidence": "source"}],
        trends=[],
        anomalies=[],
        unspecified=[],
        lineage=[{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
    )
    verified = CanonicalVaraScanResult(
        weak_signals=[{"key": "s1", "description": "signal", "evidence": "source"}],
        trends=[],
        anomalies=[],
        unspecified=[],
        lineage=[{"seq": "001", "operator_id": "JRM-01", "role": "operator", "altitude": "A2"}],
        lineage_verified=True,
    )

    assert CanonicalVaraPromoter().should_promote(unverified) is False
    assert CanonicalVaraPromoter().should_promote(verified) is True


def test_legacy_fir_without_lineage_verification_cannot_claim_eligibility():
    from src.tools import _render_fir_from_report

    fir = _render_fir_from_report(
        {
            "scan_id": "legacy-12345678",
            "signals": [],
            "canonical_conformance": {
                "lineage_present": True,
                "integrity_valid": True,
                "promotion_allowed": True,
                # Historical reports may omit lineage_verified.
            },
        },
        {},
    )

    assert "Promotion eligibility: BLOCKED" in fir
    assert "ELIGIBLE (NOT EXECUTED)" not in fir

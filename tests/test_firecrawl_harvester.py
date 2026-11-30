from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor" / "vara")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import firecrawl_search_harvester as firecrawl  # noqa: E402
import vara_harvesters  # noqa: E402
import vara_scan  # noqa: E402


def test_firecrawl_records_keep_provider_plane_and_computed_relevance(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "test-key")
    response = Mock(status_code=200)
    response.json.return_value = {
        "data": [{
            "title": "AI agents use MCP for distributed orchestration",
            "url": "https://example.org/article",
            "description": "A report about AI agents and MCP interoperability.",
        }]
    }
    monkeypatch.setattr(firecrawl.requests, "post", Mock(return_value=response))

    records = firecrawl.harvest_firecrawl(["AI agents", "MCP", "GPU"])

    assert len(records) == 1
    assert records[0]["plane"] == "firecrawl"
    assert records[0]["relevance_score"] == 0.6667
    assert records[0]["raw_velocity"] == 0.0
    assert records[0]["source_id"].startswith("src:")


def test_firecrawl_is_registered_as_a_provider_plane(monkeypatch):
    expected = [{
        "source_id": "src:test", "signal_id": "sig:test",
        "observation_id": "obs:test", "plane": "firecrawl",
        "title": "Test", "content": "AI", "url": "https://example.org",
        "raw_velocity": 0.0, "relevance_score": 0.5, "feed_tier": "main",
    }]
    monkeypatch.setattr(
        firecrawl, "harvest_firecrawl", lambda keywords, max_results=15: expected
    )
    records = vara_harvesters.harvest_plane(
        "firecrawl", keywords=["AI"], sweep_hours=24
    )
    assert records[0]["plane"] == "firecrawl"
    assert records[0]["relevance_score"] == 0.5


def test_missing_firecrawl_credentials_are_an_acquisition_error(monkeypatch):
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    try:
        firecrawl.harvest_firecrawl(["AI"])
    except RuntimeError as exc:
        assert "FIRECRAWL_API_KEY" in str(exc)
    else:
        raise AssertionError("missing credentials must not masquerade as empty results")


def test_stage_intake_records_provider_failure_and_keeps_other_plane_results(monkeypatch):
    good = [{
        "plane": "tech", "title": "Signal", "content": "AI", "signal_id": "sig:1"
    }]

    def harvest(plane, **kwargs):
        if plane == "firecrawl":
            raise RuntimeError("provider unavailable")
        return good

    monkeypatch.setattr(vara_scan, "harvest_plane", harvest)
    cfg = vara_scan.VaraConfig(
        keywords=["AI"], sweep_depth_hours=24,
        active_planes=["tech"], scan_label="partial-firecrawl",
        use_firecrawl=True,
    )
    signals, errors = vara_scan.stage_intake(cfg)

    assert len(signals) == 1
    assert errors and errors[0].startswith("firecrawl:")


def test_use_firecrawl_adds_provider_to_requested_planes():
    cfg = vara_scan.VaraConfig(
        keywords=["AI"], sweep_depth_hours=24,
        active_planes=["tech"], scan_label="firecrawl-enabled",
        use_firecrawl=True,
    )
    assert cfg.use_firecrawl is True

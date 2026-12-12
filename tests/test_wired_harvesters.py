"""Wired enrichment harvesters (transition record
~/workspace/lattice/transition-vara-wire-harvesters-2026-12-12.md).

Priority APIs (arXiv + GitHub agent topics) and differential lab-page
watches are wired into the scan path as an enrichment step after plane
intake. Tests use mocked harvesters — no live network.
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
VENDOR = str(ROOT / "vendor" / "vara")
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

import differential_harvest  # noqa: E402
import priority_harvesters  # noqa: E402
import vara_scan  # noqa: E402


def _priority_sig(source_id, plane, title="ArXiv paper on agents"):
    return {
        "source_id": source_id,
        "signal_id": "sig:priority-test",
        "observation_id": "obs:priority-test",
        "plane": plane,
        "title": title,
        "content": "A paper about AI agents and MCP orchestration.",
        "url": f"https://example.org/{source_id}",
        "raw_velocity": 0.8,
        "novelty_score": 0.5,
        "feed_tier": "main",
    }


def _diff_sig():
    return {
        "source_id": "diff:anthropic_news",
        "signal_id": "sig:diff-test",
        "observation_id": "obs:diff-test",
        "plane": "tech",
        "title": "Change detected: anthropic_news",
        "content": "Anthropic news page changed.",
        "url": "https://www.anthropic.com/news",
        "raw_velocity": 0.85,
        "novelty_score": 0.22,
        "feed_tier": "main",
        "differential": True,
    }


def _cfg(**over):
    base = dict(
        keywords=["AI", "agents"],
        sweep_depth_hours=24,
        active_planes=["tech"],
        scan_label="wired-harvesters-test",
    )
    base.update(over)
    return vara_scan.VaraConfig(**base)


def test_stage_enrichment_runs_priority_and_differential(monkeypatch):
    monkeypatch.setattr(
        priority_harvesters, "harvest_arxiv",
        lambda keywords: [_priority_sig("src:arxiv1", "scientific")],
    )
    monkeypatch.setattr(
        priority_harvesters, "harvest_github_agent_topics",
        lambda keywords: [_priority_sig("src:gh1", "tech", "mcp-server repo")],
    )
    monkeypatch.setattr(
        differential_harvest, "harvest_differential",
        lambda *a, **k: [_diff_sig()],
    )
    signals, errors = vara_scan.stage_enrichment(_cfg())

    assert errors == []
    assert {s["source_id"] for s in signals} == {"src:arxiv1", "src:gh1", "diff:anthropic_news"}
    by_id = {s["source_id"]: s for s in signals}
    assert by_id["src:arxiv1"]["enrichment_source"] == "priority:arxiv"
    assert by_id["src:gh1"]["enrichment_source"] == "priority:github"
    assert by_id["diff:anthropic_news"]["enrichment_source"] == "differential"
    # Provenance fields match the HarvestedSignal shape intake stamps.
    for sig in signals:
        assert sig["retrieved_at"]
        assert sig["source"] == sig["source_id"]
        assert sig["content_hash"] == hashlib.sha256(
            sig["content"].encode()
        ).hexdigest()
        assert sig["signal_id"].startswith("sig:")
        assert "novelty_score" in sig


def test_stage_enrichment_failure_isolation(monkeypatch):
    def _boom(keywords):
        raise RuntimeError("arXiv down")

    monkeypatch.setattr(priority_harvesters, "harvest_arxiv", _boom)
    monkeypatch.setattr(
        priority_harvesters, "harvest_github_agent_topics",
        lambda keywords: [_priority_sig("src:gh1", "tech")],
    )
    monkeypatch.setattr(
        differential_harvest, "harvest_differential",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("watch failed")),
    )
    signals, errors = vara_scan.stage_enrichment(_cfg())

    # The GitHub signal still lands; both failures are recorded, not raised.
    assert [s["source_id"] for s in signals] == ["src:gh1"]
    assert len(errors) == 2
    assert any(e.startswith("priority:arxiv:") for e in errors)
    assert any(e.startswith("differential:") for e in errors)


def test_stage_enrichment_flags_opt_out(monkeypatch):
    monkeypatch.setattr(
        priority_harvesters, "harvest_arxiv",
        lambda keywords: [_priority_sig("src:arxiv1", "scientific")],
    )
    monkeypatch.setattr(
        priority_harvesters, "harvest_github_agent_topics",
        lambda keywords: [_priority_sig("src:gh1", "tech")],
    )
    monkeypatch.setattr(
        differential_harvest, "harvest_differential",
        lambda *a, **k: [_diff_sig()],
    )
    signals, errors = vara_scan.stage_enrichment(
        _cfg(enable_priority_harvesters=False, enable_differential_harvest=False)
    )
    assert signals == []
    assert errors == []

    signals, _ = vara_scan.stage_enrichment(
        _cfg(enable_priority_harvesters=False)
    )
    assert [s["source_id"] for s in signals] == ["diff:anthropic_news"]


def test_differential_state_path_is_retargetable(tmp_path, monkeypatch):
    original = differential_harvest.DIFFERENTIAL_STATE_PATH
    try:
        target = tmp_path / "diff-state.json"
        differential_harvest.set_state_path(str(target))
        differential_harvest.save_state({"anthropic_news": {"hash": "abc", "etag": "", "url": "https://www.anthropic.com/news"}})
        assert target.is_file()
        assert differential_harvest.load_state()["anthropic_news"]["hash"] == "abc"
    finally:
        differential_harvest.set_state_path(original)


def test_run_scan_includes_enrichment_and_reports_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vara_scan, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(
        vara_scan, "harvest_plane",
        lambda plane, keywords, sweep_hours, **kw: [{
            "source_id": "src:tech1", "plane": "tech", "title": "Tech signal",
            "content": "AI agents", "url": "https://example.org/t1",
            "novelty_score": 0.5, "raw_velocity": 0.5, "feed_tier": "main",
        }],
    )
    monkeypatch.setattr(vara_scan, "stage_cluster", lambda signals, config: (signals, [], {"status": "zero_clusters", "error": None, "clusters": 0}))
    monkeypatch.setattr(
        priority_harvesters, "harvest_arxiv",
        lambda keywords: [_priority_sig("src:arxiv1", "scientific")],
    )
    monkeypatch.setattr(
        priority_harvesters, "harvest_github_agent_topics", lambda keywords: []
    )
    monkeypatch.setattr(
        differential_harvest, "harvest_differential", lambda *a, **k: []
    )
    report = vara_scan.run_vara_scan(_cfg())

    assert "src:arxiv1" in {s["source_id"] for s in report.all_signals}
    assert report.acquisition["enrichment_sources"] == [
        "priority:arxiv", "priority:github", "differential",
    ]
    assert report.acquisition["enrichment_signals"] == 1
    assert report.acquisition["enrichment_errors"] == []
    assert report.acquisition["failed_planes"] == []


def test_run_scan_enrichment_failure_is_not_a_failed_plane(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(vara_scan, "OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(
        vara_scan, "harvest_plane",
        lambda plane, keywords, sweep_hours, **kw: [{
            "source_id": "src:tech1", "plane": "tech", "title": "Tech signal",
            "content": "AI agents", "url": "https://example.org/t1",
            "novelty_score": 0.5, "raw_velocity": 0.5, "feed_tier": "main",
        }],
    )
    monkeypatch.setattr(vara_scan, "stage_cluster", lambda signals, config: (signals, [], {"status": "zero_clusters", "error": None, "clusters": 0}))
    monkeypatch.setattr(
        priority_harvesters, "harvest_arxiv",
        lambda keywords: (_ for _ in ()).throw(RuntimeError("arXiv down")),
    )
    monkeypatch.setattr(
        priority_harvesters, "harvest_github_agent_topics", lambda keywords: []
    )
    monkeypatch.setattr(
        differential_harvest, "harvest_differential", lambda *a, **k: []
    )
    report = vara_scan.run_vara_scan(_cfg())

    assert report.acquisition["failed_planes"] == []
    assert report.acquisition["enrichment_errors"]
    assert report.acquisition["enrichment_errors"][0].startswith("priority:arxiv:")
    # The plane signal still produced a report.
    assert report.acquisition["status"] == "OBSERVED_SIGNALS"


def test_firecrawl_without_key_still_fails_loudly(monkeypatch):
    """Verified behaviour, unchanged by this wiring: a firecrawl-plane
    scan with no FIRECRAWL_API_KEY raises, it does not return empty."""
    import firecrawl_search_harvester as firecrawl

    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    try:
        firecrawl.harvest_firecrawl(["AI"])
    except RuntimeError as exc:
        assert "FIRECRAWL_API_KEY" in str(exc)
    else:
        raise AssertionError("missing credentials must not masquerade as empty results")

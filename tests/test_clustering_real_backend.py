"""Real-backend clustering tests (F-06 / F-07, 2026-12-12).

Unlike tests/test_clustering.py — which uses FakeEmbedder /
FakeClusterBackend and passes whether hdbscan is installed or not —
these tests exercise the ACTUAL adapter path
(``vara_clustering.engine.cluster_signals`` with the real HDBSCAN
backend and the real LightweightEmbeddingBackend) and the report-visible
clustering status stamped by ``stage_cluster``.

Requires hdbscan (``hdbscan>=0.8.33`` in requirements.txt; CI installs
it). Skipped — visibly, as a pytest skip, not a pass — where hdbscan
is absent, so a missing backend can never again hide behind green
tests (F-07).

No live network: synthetic signals only, lightweight (hashed-token)
embeddings only.
"""

import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("hdbscan", reason="hdbscan not installed; real-backend test skipped")

# Mirror src/tools.py: the vendored tree (vara_clustering, clustering,
# vara_scan, ...) is importable only with vendor/vara on sys.path.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_VENDOR = _REPO_ROOT / "vendor" / "vara"
for _p in (str(_VENDOR), str(_REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("VARA_DATA_ROOT", str(Path(__file__).parent / ".test-data"))

from vara_clustering.engine import _backend_config, cluster_signals  # noqa: E402
from vendor.vara.vara_scan import VaraConfig, stage_cluster  # noqa: E402


def _grouped_signals():
    """Two tight vocab groups + one outlier, as harvested signals."""
    return [
        {"signal_id": "a1", "plane": "tech",
         "content": "model context protocol agents use tools for tool calls and planning"},
        {"signal_id": "a2", "plane": "tech",
         "content": "model context protocol agents coordinate tools and planning with tool calls"},
        {"signal_id": "a3", "plane": "tech",
         "content": "agents use model context protocol for tool calls planning tools"},
        {"signal_id": "b1", "plane": "economic",
         "content": "central bank raises interest rates inflation target policy hike"},
        {"signal_id": "b2", "plane": "economic",
         "content": "interest rates inflation central bank policy hike target"},
        {"signal_id": "b3", "plane": "economic",
         "content": "central bank policy hike interest rates inflation target"},
        {"signal_id": "c1", "plane": "tech",
         "content": "quantum superconducting qubits error correction coherence"},
    ]


def _backend_config_for_test():
    return {
        "min_cluster_size": 2,
        "min_samples": 1,
        "metric": "cosine",
        "cluster_selection_epsilon": 0.0,
        "embedding_backend": "lightweight",
        "embedding_dimensions": 256,
    }


def test_cosine_config_translates_to_euclidean():
    """hdbscan rejects metric='cosine' outright (verified Dec 12,
    hdbscan 0.8.44: ValueError 'Unrecognized metric'). The adapter
    must translate it to euclidean — the declared config metric stays
    'cosine', the backend receives the equivalent."""
    cfg = _backend_config({"metric": "cosine"})
    assert cfg.metric == "euclidean"
    cfg = _backend_config({"metric": "euclidean"})
    assert cfg.metric == "euclidean"


def test_adapter_clusters_real_signals_with_cosine_config():
    """Real HDBSCAN path: clusters form, cosine config does not raise,
    and the status says which engine/embeddings actually ran."""
    enriched, clusters, status = cluster_signals(
        _grouped_signals(),
        scan_id="real-backend-test",
        backend_config=_backend_config_for_test(),
        return_status=True,
    )
    assert status["status"] == "ok", status
    assert status["error"] is None
    assert status["engine"] == "hdbscan"
    assert status["metric_requested"] == "cosine"
    assert status["metric_applied"] == "euclidean"
    assert status["embedding_backend"] == "lightweight"
    assert "not model embeddings" in status["embedding"]
    assert len(clusters) >= 1
    assert all(c["method"] == "hdbscan_semantic" for c in clusters)
    clustered = {s["signal_id"] for s in enriched if s.get("cluster_id")}
    # The two vocab groups must each be clustered (the outlier may or
    # may not join a cluster; hashed embeddings are coarse).
    assert {"a1", "a2", "a3"} <= clustered
    assert {"b1", "b2", "b3"} <= clustered
    # The two groups must not be merged into one cluster.
    by_id = {s["signal_id"]: s.get("cluster_id") for s in enriched}
    assert by_id["a1"] != by_id["b1"]


def test_adapter_zero_clusters_is_honest_not_degraded():
    """Disjoint vocabularies: the backend runs clean and finds nothing.
    Status must be zero_clusters with no error — distinguishable from
    a backend failure, which is 'degraded'."""
    signals = [
        {"signal_id": f"d{i}", "plane": "tech", "content": text}
        for i, text in enumerate([
            "quokka marsupial macropodidae herbivore nocturnal pouch",
            "soldering flux rosin eutectic reflow stencil paste",
            "fjord moraine isostatic rebound glacial till varve",
            "quasar blazar accretion magnetohydrodynamic synchrotron",
        ])
    ]
    enriched, clusters, status = cluster_signals(
        signals,
        scan_id="real-backend-zero",
        backend_config=_backend_config_for_test(),
        return_status=True,
    )
    assert status["status"] in ("zero_clusters", "ok")
    assert status["error"] is None
    assert all(s.get("cluster_id") is None for s in enriched)


def test_adapter_too_few_signals_is_reported():
    enriched, clusters, status = cluster_signals(
        [{"signal_id": "only", "plane": "tech", "content": "one signal"}],
        scan_id="real-backend-one",
        backend_config=_backend_config_for_test(),
        return_status=True,
    )
    assert status["status"] == "too_few_signals"
    assert clusters == []
    assert enriched[0]["cluster_id"] is None


def test_adapter_backend_failure_is_visible_not_silent(monkeypatch):
    """If the engine raises, the adapter still degrades to all-noise
    (never an exception into the scan) — but the status must say
    'degraded' with the error, not masquerade as zero clusters."""

    class _Boom:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("simulated hdbscan failure")

    import clustering
    monkeypatch.setattr(clustering, "ClusteringEngine", _Boom)
    enriched, clusters, status = cluster_signals(
        _grouped_signals(),
        scan_id="real-backend-boom",
        backend_config=_backend_config_for_test(),
        return_status=True,
    )
    assert clusters == []
    assert all(s.get("cluster_id") is None for s in enriched)
    assert status["status"] == "degraded"
    assert "simulated hdbscan failure" in (status["error"] or "")


def test_stage_cluster_stamps_report_visible_status():
    """stage_cluster returns (signals, clusters, status) and the status
    names the real engine and the hashed-token default embedding."""
    config = VaraConfig(
        keywords=["AI"], sweep_depth_hours=24,
        active_planes=["tech", "economic"], scan_label="real-backend-stage",
    )
    signals, clusters, status = stage_cluster(_grouped_signals(), config)
    assert status["status"] == "ok", status
    assert status["engine"] == "hdbscan"
    assert "not model embeddings" in status["embedding"]
    assert status["clusters"] == len(clusters)
    assert status["clustered_signals"] >= 6
    assert status["noise_signals"] == len(signals) - status["clustered_signals"]
    assert all(s.get("cluster_state") in ("clustered", "noise") for s in signals)


def test_stage_cluster_failure_is_degraded_in_status(monkeypatch):
    """If cluster_signals raises, stage_cluster degrades to all-noise
    AND stamps status=degraded — the report-visible marker F-07
    requires (previously this was log-only)."""
    import vara_clustering.engine as adapter

    def _raise(*args, **kwargs):
        raise RuntimeError("simulated adapter failure")

    monkeypatch.setattr(adapter, "cluster_signals", _raise)
    config = VaraConfig(
        keywords=["AI"], sweep_depth_hours=24,
        active_planes=["tech"], scan_label="real-backend-stage-fail",
    )
    signals, clusters, status = stage_cluster(_grouped_signals(), config)
    assert clusters == []
    assert all(s.get("cluster_state") == "noise" for s in signals)
    assert status["status"] == "degraded"
    assert "simulated adapter failure" in (status["error"] or "")


def test_stage_cluster_no_signals_is_not_run():
    config = VaraConfig(
        keywords=["AI"], sweep_depth_hours=24,
        active_planes=["tech"], scan_label="real-backend-empty",
    )
    signals, clusters, status = stage_cluster([], config)
    assert signals == [] and clusters == []
    assert status["status"] == "not_run"

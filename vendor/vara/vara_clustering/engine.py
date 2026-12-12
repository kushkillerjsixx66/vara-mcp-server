"""HDBSCAN-backed engine behind the canonical vara_clustering interface.

Operator ruling (2026-10-23): the canonical Vara modules run the server,
with the vendored HDBSCAN semantic backend kept as the clustering engine.
This module is that adapter — it is NOT canonical code. It implements the
canonical `cluster_signals(signals, scan_id)` contract (canonical
models.Cluster dicts, canonical lineage attached to every cluster) on
top of the vendored `clustering` package (ClusteringEngine + HDBSCAN
backend + lightweight embeddings).

Degradation contract: if the HDBSCAN backend is unavailable or fails,
all signals are returned unclustered (cluster_id None) with an empty
cluster list and the failure is logged — the same all-noise shape an
unclustered scan produces, never an exception into the scan pipeline.
Since F-07 (2026-12-12) the failure is also *reported*: pass
``return_status=True`` to get a third return value, a status dict
(``status`` / ``error`` / engine + embedding provenance), so a caller
can stamp it on the scan report and a backend-failed scan is
distinguishable from a genuinely zero-cluster scan. The default
two-tuple return is unchanged for existing callers.

Embedding honesty (F-06): the default embedding backend is
``LightweightEmbeddingBackend`` — hashed unigram/bigram tokens in 256
dimensions, NOT model embeddings. SentenceTransformer is opt-in via
``embedding_backend="sentence_transformer"``. Nothing here is the
canonical lexical engine (token cosine >= 0.34, connected components);
that engine is not called by this adapter, and its 0.34 threshold is
dead in the live path. Which engine is canonical is an open operator
ruling, not decided by this module.
"""
from __future__ import annotations

import logging
from collections import Counter
from typing import List, Mapping, Tuple

from .lineage import build_lineage
from .models import Cluster

logger = logging.getLogger(__name__)


def _backend_config(overrides: dict = None):
    bc = overrides or {}
    # Adapter translation: the vendored embedding backend returns
    # L2-normalized vectors, on which euclidean distance is a monotone
    # transform of cosine distance — while current hdbscan builds
    # reject metric="cosine" outright. The declared config metric
    # stays "cosine"; the backend receives the equivalent.
    backend_metric = bc.get("metric", "cosine")
    if backend_metric == "cosine":
        backend_metric = "euclidean"

    class Cfg:
        min_cluster_size = int(bc.get("min_cluster_size", 2))
        min_samples = int(bc.get("min_samples", 1))
        metric = backend_metric
        cluster_selection_epsilon = float(bc.get("cluster_selection_epsilon", 0.0))
        embedding_model = bc.get("embedding_model") or None
        embedding_backend = bc.get("embedding_backend", "lightweight")
        embedding_dimensions = int(bc.get("embedding_dimensions", 256))
        enable_incremental_lineage = bool(bc.get("enable_incremental_lineage", False))

    return Cfg()


def cluster_signals(
    signals: List[Mapping],
    scan_id: str = "",
    similarity_threshold: float = 0.34,
    min_cluster_size: int = 2,
    coherence_threshold: float = 0.30,
    backend_config: dict = None,
    return_status: bool = False,
) -> Tuple[List[dict], List[dict]]:
    """Cluster signals with the HDBSCAN backend; canonical-shaped output.

    `similarity_threshold` is accepted for signature parity with the
    canonical lexical engine; the density-based backend does not use it.
    `min_cluster_size` is likewise set on the backend config default (2).

    With ``return_status=True`` a third value is returned: a status dict
    with ``status`` in {ok, zero_clusters, too_few_signals, degraded},
    ``error`` (str or None), and engine/embedding provenance. ``status``
    is ``degraded`` when the backend raised or recorded a failure, so a
    backend-failed scan is distinguishable from a genuine zero-cluster
    scan; ``zero_clusters`` means the backend ran clean and found no
    cluster; ``too_few_signals`` means fewer than 2 signals were given
    (the engine cannot cluster a single signal).
    """
    bc = backend_config or {}
    embedding_backend = bc.get("embedding_backend", "lightweight")
    metric_requested = bc.get("metric", "cosine")
    metric_applied = (
        "euclidean" if metric_requested == "cosine" else metric_requested
    )

    def _status(status: str, error=None, clusters=()):
        return {
            "status": status,
            "error": error,
            "engine": "hdbscan",
            "embedding_backend": embedding_backend,
            "embedding": (
                "LightweightEmbeddingBackend: hashed unigram/bigram "
                "tokens, 256-dim, L2-normalized — not model embeddings"
                if embedding_backend == "lightweight"
                else "SentenceTransformer (model embeddings)"
            ),
            "metric_requested": metric_requested,
            "metric_applied": metric_applied,
            "clusters": len(clusters),
        }

    def _ret(enriched_, clusters_):
        if return_status:
            return enriched_, clusters_, _status(
                "ok" if clusters_ else "zero_clusters", None, clusters_
            )
        return enriched_, clusters_

    if not signals:
        if return_status:
            return [], [], _status("too_few_signals", "no signals given", [])
        return [], []

    enriched = [dict(s) for s in signals]

    if len(signals) < 2:
        for s in enriched:
            s["cluster_id"] = None
        if return_status:
            return enriched, [], _status(
                "too_few_signals", "fewer than 2 signals; cannot cluster", []
            )
        return enriched, []

    try:
        from clustering import ClusteringEngine

        engine = ClusteringEngine(config=_backend_config(backend_config), logger=logger)
        result = engine.cluster([dict(s) for s in signals])
    except Exception as exc:  # backend unavailable: degrade to all-noise
        logger.error("HDBSCAN backend unavailable, returning unclustered: %s", exc)
        for s in enriched:
            s["cluster_id"] = None
        if return_status:
            return enriched, [], _status("degraded", f"{type(exc).__name__}: {exc}", [])
        return enriched, []

    # The HDBSCAN backend swallows its own fit failures into empty
    # labels (all-noise downstream); its recorded last_error is the
    # only trace. Surface it here so the failure is report-visible.
    backend_error = getattr(getattr(engine, "hdbscan", None), "last_error", None)
    if backend_error:
        logger.error("HDBSCAN backend failed inside run: %s", backend_error)
        for s in enriched:
            s["cluster_id"] = None
        if return_status:
            return enriched, [], _status("degraded", backend_error, [])
        return enriched, []

    by_id = {}
    for idx, s in enumerate(enriched):
        sid = s.get("signal_id") or engine._signal_id(s, idx)
        s["signal_id"] = sid
        by_id[sid] = s

    clusters: List[dict] = []
    for cluster in result.clusters:
        members = [by_id[mid] for mid in cluster.member_ids if mid in by_id]
        if not members:
            continue
        coherence = float(cluster.metadata.get("avg_probability", 0.0))
        status = (
            "coherent_candidate"
            if coherence >= coherence_threshold
            else "fragmented_candidate"
        )
        planes = Counter(str(m.get("plane", "unknown")) for m in members)
        lineage = build_lineage(scan_id, members)
        # Port adaptation: canonical member_count counts observation_ids,
        # which server-harvested signals do not carry; fall back to the
        # signal count so lineage is never reported as zero-member.
        if not lineage.get("member_count"):
            lineage["member_count"] = len(lineage.get("signal_ids", []))
        canonical = Cluster(
            cluster_id=cluster.cluster_id,
            member_ids=list(cluster.member_ids),
            centroid=list(cluster.centroid),
            plane_distribution=dict(planes),
            coherence=coherence,
            method="hdbscan_semantic",
            candidate=True,
            lineage=lineage,
            status=status,
        ).to_dict()
        clusters.append(canonical)
        for m in members:
            m["cluster_id"] = cluster.cluster_id
            membership = result.soft_membership.get(m["signal_id"], {})
            m["cluster_probability"] = float(
                membership.get(cluster.cluster_id, coherence)
            )
            m["cluster_coherence"] = round(coherence, 4)
            m["cluster_method"] = "hdbscan_semantic"
            m["cluster_status"] = status

    clustered_ids = {mid for c in result.clusters for mid in c.member_ids}
    for s in enriched:
        if s["signal_id"] not in clustered_ids:
            s["cluster_id"] = None

    clusters = sorted(clusters, key=lambda c: c["cluster_id"])
    return _ret(enriched, clusters)

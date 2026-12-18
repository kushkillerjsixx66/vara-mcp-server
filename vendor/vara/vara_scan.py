"""
vara_scan.py — Vara Scan Pipeline Orchestrator (MCP vendor)
Dual-track (high + weak), entity first-seen enrichment, Sentinel + Veil/Vault.
"""
from __future__ import annotations

import hashlib
import json
import datetime
import uuid
import os
import logging
from dataclasses import dataclass, field, asdict
from typing import Optional, List

from vara_sentinel import run_sentinel, sentinel_to_vault_handoff
from vara_veil_vault import VeilReport, run_veil

logger = logging.getLogger("vara.scan")

DRIFT_LOG_PATH = "vara_drift_log.json"
OUTPUT_DIR = "vara_output"

VALID_PLANES = {
    "social", "scientific", "tech", "adjacent_possible",
    "economic", "dark", "geopolitical", "persons", "firecrawl",
}


@dataclass
class VaraConfig:
    keywords: list
    sweep_depth_hours: int
    active_planes: list
    scan_label: str
    velocity_spike_threshold: float = 3.5
    fringe_to_main_ratio: float = 0.40
    output_formats: list = field(default_factory=lambda: ["markdown", "json"])
    extra_rss_feeds: list = field(default_factory=list)
    extra_substacks: list = field(default_factory=list)
    # True entity targeting: when non-empty, only signals naming at least
    # one of these entities (word-boundary match over title + content)
    # proceed past enrichment; the rest are counted in the report's
    # entity_filter stats, never silently dropped.
    target_entities: list = field(default_factory=list)
    use_firecrawl: bool = False
    enable_dual_track: bool = True
    # Wired enrichment harvesters (transition record
    # ~/workspace/lattice/transition-vara-wire-harvesters-2026-12-12.md):
    # priority APIs (arXiv + GitHub agent topics) and differential
    # lab-page watches. Default on; each source is failure-isolated in
    # stage_enrichment, so disabling is a per-scan opt-out, not a rescue.
    enable_priority_harvesters: bool = True
    enable_differential_harvest: bool = True
    high_novelty_floor: float = 0.15
    weak_novelty_floor: float = 0.05
    # Plane bind floor (2026-11-06 fix): per-plane guarantee — a plane that
    # harvested coherent signals but placed none in either track gets its
    # top-N coherent signals (by novelty) admitted via the weak track.
    # 0 disables the guarantee.
    plane_bind_floor: int = 5
    enable_multi_timescale: bool = True
    timescale_windows: list = field(default_factory=lambda: [6, 24, 72, 168])
    config_hash: str = ""
    # Semantic clustering contract
    clustering_min_cluster_size: int = 2
    clustering_min_samples: int = 1
    clustering_metric: str = "cosine"
    cluster_selection_epsilon: float = 0.0
    embedding_model: str = "all-MiniLM-L6-v2"
    embedding_backend: str = "lightweight"
    embedding_dimensions: int = 256
    enable_incremental_lineage: bool = True
    # Veil scope flag (Veil #1 repair, 2026-12-18): only FIR-cycle scans
    # advance Veil state. Default False (fail closed): a scan that does
    # not explicitly opt in — targeted, diagnostic, or ad-hoc — must
    # never advance missed-scan TTL or create holds. When False,
    # run_vara_scan skips run_veil entirely. Deliberately NOT part of
    # compute_hash: the hash pins the harvest instrument, and veil
    # advance is a state-scope flag, not a harvest parameter.
    veil_advance: bool = False

    def compute_hash(self) -> str:
        payload = json.dumps(
            {
                "keywords": sorted(self.keywords),
                "target_entities": sorted(self.target_entities),
                "sweep_depth_hours": self.sweep_depth_hours,
                "active_planes": sorted(self.active_planes),
                "scan_label": self.scan_label,
                "enable_dual_track": self.enable_dual_track,
                "high_novelty_floor": self.high_novelty_floor,
                "weak_novelty_floor": self.weak_novelty_floor,
                "plane_bind_floor": self.plane_bind_floor,
                "clustering_min_cluster_size": self.clustering_min_cluster_size,
                "clustering_min_samples": self.clustering_min_samples,
                "clustering_metric": self.clustering_metric,
                "cluster_selection_epsilon": self.cluster_selection_epsilon,
                "embedding_model": self.embedding_model,
                "embedding_backend": self.embedding_backend,
                "embedding_dimensions": self.embedding_dimensions,
                "enable_incremental_lineage": self.enable_incremental_lineage,
                "use_firecrawl": self.use_firecrawl,
                "enable_priority_harvesters": self.enable_priority_harvesters,
                "enable_differential_harvest": self.enable_differential_harvest,
            },
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass
class VaraScanReport:
    scan_id: str
    scan_label: str
    timestamp: str
    config_hash: str
    keywords: list
    active_planes: list
    signals: list
    clusters: list
    drift_log: list
    null_result: bool
    error: Optional[str] = None
    sentinel: Optional[dict] = None
    routing: Optional[dict] = None
    entity_filter: Optional[dict] = None
    # Instrument provenance (2026-11-06): per-plane harvested/kept/bound/
    # pruned counts + the effective keyword vocabulary in force, so a
    # later cycle can pin the instrument before comparing scans.
    instrument: Optional[dict] = None
    weak_signals: Optional[list] = None
    # Defect C: the FULL harvested set with per-signal provenance +
    # disposition — including blocked/pruned/deferred/veil-held signals,
    # which are absent from `signals` (output only). Marked, not dropped.
    all_signals: Optional[list] = None
    acquisition: Optional[dict] = None
    # Veil scope flag as run (Veil #1 repair, 2026-12-18): False means
    # run_veil was skipped entirely and Veil state is untouched by
    # this scan; True means the scan advanced Veil state as a FIR cycle.
    veil_advance: bool = False
    # Clustering status (F-07, 2026-12-12): report-visible, so a scan
    # whose clustering backend failed is distinguishable from a scan
    # that genuinely found zero clusters. Shape: {"status": ok |
    # zero_clusters | too_few_signals | degraded | not_run, "error": str
    # | None, "engine": "hdbscan", "embedding_backend": ...,
    # "embedding": ..., "metric_requested": ..., "metric_applied": ...,
    # "clusters": int}. None only on reports built before this field.
    clustering: Optional[dict] = None


def harvest_plane(plane: str, keywords: list, sweep_hours: int, **kwargs) -> list:
    from vara_harvesters import harvest_plane as _hp
    return _hp(plane=plane, keywords=keywords, sweep_hours=sweep_hours, **kwargs)


def stage_intake(config: VaraConfig) -> tuple:
    errors = []
    if not config.keywords:
        errors.append("keywords empty")
    if config.sweep_depth_hours <= 0:
        errors.append("sweep_depth_hours must be > 0")
    if not config.active_planes and not config.use_firecrawl:
        errors.append("active_planes empty and Firecrawl not enabled")
    if errors:
        return [], errors
    all_signals = []
    requested_planes = list(config.active_planes or [])
    if config.use_firecrawl and "firecrawl" not in requested_planes:
        requested_planes.append("firecrawl")
    for plane in requested_planes:
        try:
            plane_sigs = harvest_plane(
                plane=plane,
                keywords=config.keywords,
                sweep_hours=config.sweep_depth_hours,
                extra_rss_feeds=config.extra_rss_feeds,
                extra_substacks=config.extra_substacks,
            )
            # Defect C: guarantee provenance fields at intake for any
            # harvester that did not stamp them itself.
            intake_ts = datetime.datetime.utcnow().isoformat()
            for sig in plane_sigs:
                if isinstance(sig, dict):
                    sig.setdefault("retrieved_at", intake_ts)
                    if not sig.get("source"):
                        sig["source"] = sig.get("source_id") or sig.get("url") or ""
                    if not sig.get("content_hash"):
                        sig["content_hash"] = hashlib.sha256(
                            str(sig.get("content") or "").encode()
                        ).hexdigest()
                    # PORT FIX (PR #14, Codex P1): canonical harvesters emit
                    # relevance_score; the dual-track splitter and Sentinel
                    # consume novelty_score. Map at the boundary so no
                    # harvested signal is silently evaluated as zero
                    # novelty. (Vendor-line novelty was relevance-derived.)
                    if "novelty_score" not in sig and sig.get("relevance_score") is not None:
                        sig["novelty_score"] = sig["relevance_score"]
                    # PORT FIX (PR #14, Codex P2): signal identity must be
                    # a function of the persisted record. The Veil
                    # migration reconstructs legacy IDs via
                    # _compute_signal_id over STORED (truncated) content,
                    # while harvesters compute it over full content — so
                    # re-base any sig:-identity here, over the stored form.
                    _sid = sig.get("signal_id")
                    if isinstance(_sid, str) and _sid.startswith("sig:"):
                        try:
                            from vara_harvesters import _compute_signal_id

                            sig["signal_id"] = _compute_signal_id(
                                sig.get("plane", ""),
                                sig.get("title", ""),
                                sig.get("content", ""),
                            )
                        except Exception:
                            pass
            all_signals.extend(plane_sigs)
            logger.info("Intake plane=%s signals=%d", plane, len(plane_sigs))
        except Exception as e:
            message = f"{plane}: {type(e).__name__}: {e}"
            errors.append(message)
            logger.error("Intake plane=%s failed: %s", plane, e)
    return all_signals, errors


def _stamp_enrichment_provenance(sig: dict, enrichment_source: str) -> None:
    """Stamp the same provenance fields stage_intake stamps, plus the
    enrichment source that produced the signal, so enrichment signals are
    indistinguishable in shape from plane signals downstream."""
    intake_ts = datetime.datetime.utcnow().isoformat()
    sig.setdefault("retrieved_at", intake_ts)
    if not sig.get("source"):
        sig["source"] = sig.get("source_id") or sig.get("url") or ""
    if not sig.get("content_hash"):
        sig["content_hash"] = hashlib.sha256(
            str(sig.get("content") or "").encode()
        ).hexdigest()
    if "novelty_score" not in sig and sig.get("relevance_score") is not None:
        sig["novelty_score"] = sig["relevance_score"]
    sig["enrichment_source"] = enrichment_source
    # Re-base identity over the stored (truncated) form, as intake does,
    # so the Veil migration reconstructs the same signal_id.
    _sid = sig.get("signal_id")
    if isinstance(_sid, str) and _sid.startswith("sig:"):
        try:
            from vara_harvesters import _compute_signal_id

            sig["signal_id"] = _compute_signal_id(
                sig.get("plane", ""),
                sig.get("title", ""),
                sig.get("content", ""),
            )
        except Exception:
            pass


def stage_enrichment(config: VaraConfig) -> tuple:
    """Run the wired enrichment harvesters after plane intake.

    Priority APIs (arXiv + GitHub agent topics) and differential lab-page
    watches. Each source is failure-isolated: a source failure is logged
    and recorded in the returned errors list, and never fails the scan or
    drops the plane signals. Returns (signals, errors); errors are
    surfaced in the report's acquisition.enrichment_errors, not as failed
    planes — enrichment is additive, not a plane.
    """
    signals: list = []
    errors: list = []
    if config.enable_priority_harvesters:
        try:
            from priority_harvesters import (
                harvest_arxiv,
                harvest_github_agent_topics,
            )

            for name, fn in (
                ("arxiv", harvest_arxiv),
                ("github", harvest_github_agent_topics),
            ):
                try:
                    for sig in fn(config.keywords) or []:
                        if isinstance(sig, dict):
                            _stamp_enrichment_provenance(sig, f"priority:{name}")
                            signals.append(sig)
                except Exception as e:
                    message = f"priority:{name}: {type(e).__name__}: {e}"
                    errors.append(message)
                    logger.warning("Enrichment %s failed: %s", name, e)
        except Exception as e:
            message = f"priority: {type(e).__name__}: {e}"
            errors.append(message)
            logger.warning("Enrichment priority import failed: %s", e)
    if config.enable_differential_harvest:
        try:
            from differential_harvest import harvest_differential

            for sig in harvest_differential() or []:
                if isinstance(sig, dict):
                    _stamp_enrichment_provenance(sig, "differential")
                    signals.append(sig)
        except Exception as e:
            message = f"differential: {type(e).__name__}: {e}"
            errors.append(message)
            logger.warning("Enrichment differential failed: %s", e)
    return signals, errors


def _load_drift_log() -> list:
    if not os.path.exists(DRIFT_LOG_PATH):
        return []
    try:
        with open(DRIFT_LOG_PATH, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError):
        return []


def _save_drift_log(log: list) -> None:
    # Keep last 500 entries
    trimmed = log[-500:]
    with open(DRIFT_LOG_PATH, "w") as f:
        json.dump(trimmed, f, indent=2)


def stage_drift(
    signals:    list,
    config:     VaraConfig,
    scan_id:    str,
) -> tuple:
    """
    Compare raw_velocity against prior scan history.
    Tags signals with velocity_score and detects spikes.

    Returns (enriched_signals: list[dict], drift_entries: list[dict]).
    """
    drift_log    = _load_drift_log()
    drift_entries = []
    enriched     = []

    # Build plane->velocity history from prior log
    plane_history = {}
    for entry in drift_log[-100:]:
        p  = entry.get("plane", "")
        rv = entry.get("raw_velocity", 0.0)
        plane_history.setdefault(p, []).append(rv)

    for sig in signals:
        plane = sig.get("plane", "")
        rv    = sig.get("raw_velocity", 0.0)
        hist  = plane_history.get(plane, [])

        if hist:
            import statistics as _stats
            mean_rv = _stats.mean(hist)
            std_rv  = _stats.pstdev(hist) or 0.01
            z_score = (rv - mean_rv) / std_rv
            spike   = z_score >= config.velocity_spike_threshold
        else:
            z_score = 0.0
            spike   = False

        sig["velocity_score"] = round(max(0.0, min(1.0, rv + (z_score * 0.05))), 4)
        sig["velocity_spike"] = spike
        enriched.append(sig)

        entry = {
            "scan_id":      scan_id,
            "plane":        plane,
            "source_id":    sig.get("source_id", ""),
            "raw_velocity": rv,
            "z_score":      round(z_score, 4),
            "spike":        spike,
            "timestamp":    datetime.datetime.utcnow().isoformat(),
        }
        drift_entries.append(entry)

    _save_drift_log(drift_log + drift_entries)
    return enriched, drift_entries


# ─── STAGE: CLUSTER ──────────────────────────────────────────────────────────


def stage_enrich_entities(signals: list) -> list:
    try:
        from entity_watchlist import enrich_signal_with_entities
        return [enrich_signal_with_entities(s) if isinstance(s, dict) else s for s in signals]
    except Exception:
        return signals


def stage_entity_filter(signals: list, entities: list) -> tuple:
    """True entity targeting.

    Keep only signals whose title + content name at least one target
    entity (word-boundary match via entity_watchlist.match_entities);
    stamp each kept signal with its `matched_entities`. Returns
    (kept, stats) — the dropped count is recorded in stats, so the
    filter is provenance, not silent loss.
    """
    from entity_watchlist import match_entities

    kept = []
    per_entity: dict = {}
    for sig in signals:
        if not isinstance(sig, dict):
            continue
        text = f"{sig.get('title', '')} {sig.get('content', '')}"
        matched = match_entities(text, entities)
        if matched:
            sig["matched_entities"] = matched
            for name in matched:
                per_entity[name] = per_entity.get(name, 0) + 1
            kept.append(sig)
    stats = {
        "targets": list(entities),
        "pre_filter": len(signals),
        "kept": len(kept),
        "dropped": len(signals) - len(kept),
        "per_entity": per_entity,
    }
    return kept, stats


def _order_track(signals: list, reserve_per_plane: int = 3) -> list:
    """Reserve leading slots for plane diversity, then restore novelty order."""
    if not signals:
        return []

    by_plane: dict = {}
    for signal in signals:
        plane = str(signal.get("plane") or "unknown")
        by_plane.setdefault(plane, []).append(signal)

    reserve = []
    reserve_ids = set()
    for plane_signals in by_plane.values():
        ordered = sorted(
            plane_signals,
            key=lambda signal: float(signal.get("novelty_score", 0)),
            reverse=True,
        )
        selected = ordered[:max(0, int(reserve_per_plane))]
        reserve.extend(selected)
        reserve_ids.update(id(signal) for signal in selected)

    reserve.sort(
        key=lambda signal: float(signal.get("novelty_score", 0)),
        reverse=True,
    )
    remainder = [signal for signal in signals if id(signal) not in reserve_ids]
    remainder.sort(
        key=lambda signal: float(signal.get("novelty_score", 0)),
        reverse=True,
    )
    return reserve + remainder


def _top_dropped_sample(
    pre_filter_signals: list,
    kept_signals: list,
    per_plane: int = 20,
) -> list:
    """Return the highest-novelty dropped signal per plane, capped per plane."""
    kept_ids = {id(signal) for signal in kept_signals}
    dropped_by_plane: dict = {}
    for signal in pre_filter_signals:
        if id(signal) in kept_ids:
            continue
        plane = str(signal.get("plane") or "unknown")
        dropped_by_plane.setdefault(plane, []).append(signal)

    sample = []
    for plane_signals in dropped_by_plane.values():
        ordered = sorted(
            plane_signals,
            key=lambda signal: float(signal.get("novelty_score", 0)),
            reverse=True,
        )
        selected = [dict(signal) for signal in ordered[:max(0, int(per_plane))]]
        for signal in selected:
            signal["disposition"] = "entity_dropped"
        sample.extend(selected)

    sample.sort(
        key=lambda signal: float(signal.get("novelty_score", 0)),
        reverse=True,
    )
    return sample


def _call_stage_cluster(signals: list, config: VaraConfig) -> tuple:
    """Call the canonical clustering stage with compatibility for test doubles."""
    result = stage_cluster(signals, config)
    if isinstance(result, tuple) and len(result) == 3:
        return result
    if isinstance(result, (tuple, list)) and len(result) == 2:
        clustered, clusters = result
        status = _clustering_status(
            config,
            "ok" if clusters else "zero_clusters",
            "legacy stage_cluster result",
        )
        status["clusters"] = len(clusters)
        return clustered, clusters, status
    raise TypeError("stage_cluster must return (signals, clusters[, status])")


def stage_dual_track(signals: list, config: VaraConfig) -> tuple:
    """Split into high-novelty and weak-signal tracks.

    Returns (high, weak, below_floor). Below-floor signals used to be
    dropped here entirely; they are now returned so the report can carry
    them with a pruned disposition (Defect C).
    """
    high, weak, below = [], [], []
    for sig in signals:
        if not isinstance(sig, dict):
            continue
        nov = float(sig.get("novelty_score", 0))
        if nov >= config.high_novelty_floor:
            sig["track"] = "high"
            high.append(sig)
        elif nov >= config.weak_novelty_floor:
            sig["track"] = "weak"
            weak.append(sig)
        else:
            sig["track"] = "below_floor"
            below.append(sig)

    # Plane bind floor (2026-11-06 fix, transplanted onto live main).
    # Novelty is an absolute keyword density scored against vocabularies
    # whose size varies widely by plane (tech's domain list is the
    # 159-term DEFAULT_KEYWORDS; the other planes carry 11–25 domain
    # terms each). A single global floor therefore prunes whole planes
    # whose score distribution sits lower — FIR-025: bound 135, all tech,
    # six planes at zero. Guarantee: a plane that harvested coherent
    # signals but placed NONE in either track gets its
    # top-`plane_bind_floor` coherent signals (novelty > 0, non-empty
    # title or content) admitted through the weak track, stamped
    # `plane_bind_floor` so the Sentinel honours the guarantee at G1/G2.
    # Planes with any tracked signal are untouched, so scans whose planes
    # all place normally — including tech-only scans — behave as before.
    floor_n = max(0, int(getattr(config, "plane_bind_floor", 0) or 0))
    if floor_n and below:
        tracked_planes = {
            sig.get("plane") for sig in high + weak if isinstance(sig, dict)
        }
        by_plane: dict = {}
        for sig in below:
            by_plane.setdefault(sig.get("plane"), []).append(sig)
        rescued_ids: set = set()
        for plane, sigs in by_plane.items():
            if plane in tracked_planes:
                continue
            coherent = [
                s for s in sigs
                if float(s.get("novelty_score", 0)) > 0
                and ((s.get("title") or "").strip() or (s.get("content") or "").strip())
            ]
            coherent.sort(
                key=lambda s: float(s.get("novelty_score", 0)), reverse=True
            )
            for sig in coherent[:floor_n]:
                sig["track"] = "weak"
                sig["plane_bind_floor"] = True
                rescued_ids.add(id(sig))
                weak.append(sig)
        if rescued_ids:
            below = [s for s in below if id(s) not in rescued_ids]
    return high, weak, below


def _clustering_status(config: VaraConfig, status: str, error=None, clusters=()) -> dict:
    """Build the report-visible clustering status dict (F-07).

    The default embedding backend is LightweightEmbeddingBackend —
    hashed unigram/bigram tokens, 256-dim, L2-normalized — NOT model
    embeddings (F-06). SentenceTransformer is opt-in. The declared
    config metric stays "cosine"; hdbscan rejects cosine outright, so
    the adapter applies euclidean, which is a monotone transform of
    cosine distance on L2-normalized vectors.
    """
    backend = getattr(config, "embedding_backend", "lightweight")
    metric_requested = config.clustering_metric
    return {
        "status": status,
        "error": error,
        "engine": "hdbscan",
        "embedding_backend": backend,
        "embedding": (
            "LightweightEmbeddingBackend: hashed unigram/bigram tokens, "
            "256-dim, L2-normalized — not model embeddings"
            if backend == "lightweight"
            else "SentenceTransformer (model embeddings)"
        ),
        "metric_requested": metric_requested,
        "metric_applied": (
            "euclidean" if metric_requested == "cosine" else metric_requested
        ),
        "clusters": len(clusters),
    }


def _merge_clustering_statuses(statuses: list) -> dict:
    """Merge per-track clustering statuses for the scan report.

    Degraded wins over everything (a failed track must not be hidden
    by a healthy one); otherwise the worst non-ok status wins, with
    the error of the first degraded track, if any.
    """
    if not statuses:
        return _clustering_status(VaraConfig(), "not_run", "clustering did not run")
    worst = "ok"
    error = None
    total_clusters = 0
    for s in statuses:
        total_clusters += s.get("clusters", 0)
        if s.get("status") == "degraded":
            worst = "degraded"
            error = error or s.get("error")
        elif worst != "degraded" and s.get("status") in (
            "too_few_signals", "zero_clusters",
        ):
            worst = s["status"]
    merged = dict(statuses[0])
    merged["status"] = worst
    merged["error"] = error
    merged["clusters"] = total_clusters
    return merged


def stage_cluster(signals: list, config: VaraConfig) -> tuple:
    """Cluster via the canonical vara_clustering contract.

    PORT (Fork 2, 2026-10-23): the canonical clustering interface is
    ``vara_clustering.engine.cluster_signals(signals, scan_id)``; per
    operator ruling the backend behind that contract remains the
    HDBSCAN semantic engine (vendored ``clustering`` package). The
    adapter returns canonical Cluster records (with lineage) and this
    stage stamps membership back onto the signal dicts. Noise is
    preserved, never silently discarded.

    Returns (signals, clusters, status). ``status`` is the
    report-visible clustering status dict (F-07): a backend failure
    degrades to all-noise AND is stamped here, so it is
    distinguishable in the report from a genuine zero-cluster scan.

    Embedding honesty (F-06): the default backend is
    LightweightEmbeddingBackend — hashed tokens, not model embeddings.
    This is NOT the canonical lexical engine (token cosine >= 0.34);
    that engine is not called by this stage and its 0.34 threshold is
    dead in the live path. Which engine is canonical is an open
    operator ruling, not decided here.
    """
    if not signals:
        return [], [], _clustering_status(config, "not_run", "no signals to cluster")
    try:
        from vara_clustering.engine import cluster_signals

        backend_config = {
            "min_cluster_size": max(2, int(config.clustering_min_cluster_size)),
            "min_samples": max(1, int(config.clustering_min_samples)),
            "metric": config.clustering_metric,
            "cluster_selection_epsilon": float(config.cluster_selection_epsilon),
            "embedding_model": config.embedding_model,
            "embedding_backend": getattr(config, "embedding_backend", "lightweight"),
            "embedding_dimensions": getattr(config, "embedding_dimensions", 256),
            "enable_incremental_lineage": bool(config.enable_incremental_lineage),
        }
        _clustered, clusters, status = cluster_signals(
            signals,
            scan_id=getattr(config, "scan_id", "") or "",
            backend_config=backend_config,
            return_status=True,
        )
        member_of = {}
        coherence_of = {}
        for c in clusters:
            coherence_of[c["cluster_id"]] = c.get("coherence", 0.0)
            for mid in c.get("member_ids", []):
                member_of[mid] = c["cluster_id"]
        for signal in signals:
            sid = signal.get("signal_id")
            if sid and sid in member_of:
                signal["cluster_id"] = member_of[sid]
                # Canonical coherence = mean membership probability.
                signal["cluster_probability"] = coherence_of.get(member_of[sid], 0.0)
                signal["cluster_state"] = "clustered"
            else:
                signal["cluster_id"] = None
                signal["cluster_probability"] = 0.0
                signal["cluster_state"] = "noise"
        # Enrich the adapter status with the membership counts this
        # stage actually stamped, so the report agrees with the signals.
        status["clusters"] = len(clusters)
        status["clustered_signals"] = len(member_of)
        status["noise_signals"] = len(signals) - len(member_of)
        return signals, clusters, status
    except Exception as exc:
        logger.error("Canonical clustering unavailable: %s", exc)
        for signal in signals:
            signal["cluster_id"] = None
            signal["cluster_probability"] = 0.0
            signal["cluster_state"] = "noise"
        status = _clustering_status(
            config, "degraded", f"{type(exc).__name__}: {exc}"
        )
        status["clustered_signals"] = 0
        status["noise_signals"] = len(signals)
        return signals, [], status


def _empty_plane_entry() -> dict:
    return {
        "harvested": 0, "kept": 0, "bound": 0,
        "pruned": 0, "blocked": 0, "veil_held": 0,
        "plane_bind_floor": 0,
    }


def _build_instrument(
    all_harvested: list,
    config: VaraConfig,
    entity_filter_stats: Optional[dict] = None,
    pre_filter_plane_counts: Optional[dict] = None,
) -> dict:
    """Per-plane flow counts + effective keyword vocabulary for one scan.

    Counts are derived from the disposition-stamped harvested set:
    ``harvested`` = signals the plane produced that reached the track
    split; ``kept`` = signals that entered a track (high or weak —
    including any admitted by the plane bind floor); ``sentinel_passed``
    remains a scan-output eligibility state, and ``veil_review_due``
    counts held signals that reached the review threshold. ``veil_promoted``
    is always 0 under the evidence-only Veil rule (operator ruling
    2026-12-12). Vault commitment and canonization remain zero because
    this runtime does not execute those authority-bearing transitions.

    Live-pipeline stage mapping (transplant note): live main runs the
    strict entity-filter stage (98d130c) BETWEEN harvest and the track
    split, and signals it drops never enter the disposition-stamped set.
    So here ``harvested`` counts the post-filter set the rest of the
    pipeline sees, and — when the stage ran — each plane also carries
    ``entity_dropped`` (pre-filter plane count minus ``harvested``), so
    true intake per plane = harvested + entity_dropped. The stage's own
    global stats are echoed verbatim under ``entity_filter``. ``kept``
    counts only signals with an actual high/weak track: unlike the
    snapshot pipeline, an untracked signal here means entity-dropped,
    not kept.

    The vocabulary block mirrors the harvester scoring exactly: each
    signal's density is computed over caller keywords + the plane's
    DOMAIN_KEYWORDS entry (falling back to the caller set when the plane
    has no entry; the caller set itself falls back to DEFAULT_KEYWORDS
    when empty). ``effective_vocabulary_hash`` is the SHA-256 of the
    sorted, lowercased union of every term in force across the scan's
    active planes, newline-joined — a later cycle can compare hashes
    before comparing results.
    """
    planes: dict = {}
    for sig in all_harvested:
        if not isinstance(sig, dict):
            continue
        # Enrichment signals are reported in acquisition and provenance;
        # they are not plane-intake samples for these per-plane flow counts.
        if sig.get("enrichment_source"):
            continue
        plane = sig.get("plane") or "unknown"
        entry = planes.setdefault(plane, _empty_plane_entry())
        entry["harvested"] += 1
        if sig.get("track") in ("high", "weak"):
            entry["kept"] += 1
        if sig.get("plane_bind_floor"):
            entry["plane_bind_floor"] += 1
        disp = sig.get("disposition", "harvested")
        if disp == "sentinel_passed":
            entry["bound"] += 1
            entry["sentinel_passed"] = entry.get("sentinel_passed", 0) + 1
        elif disp == "vault_bound":
            entry["bound"] += 1
        elif disp == "veil_held" and sig.get("veil_review_due"):
            entry["veil_review_due"] = entry.get("veil_review_due", 0) + 1
        elif disp == "pruned":
            entry["pruned"] += 1
        elif disp == "blocked":
            entry["blocked"] += 1
        elif disp == "veil_held":
            entry["veil_held"] += 1

    if pre_filter_plane_counts:
        for plane, pre_count in pre_filter_plane_counts.items():
            entry = planes.setdefault(plane, _empty_plane_entry())
            entry["entity_dropped"] = pre_count - entry["harvested"]

    vocabulary: dict = {}
    try:
        from vara_harvesters import DEFAULT_KEYWORDS, DOMAIN_KEYWORDS

        caller = list(config.keywords or [])
        caller_set = {str(k).lower() for k in caller} or {
            str(k).lower() for k in DEFAULT_KEYWORDS
        }
        combined: set = set()
        per_plane_effective: dict = {}
        domain_counts: dict = {}
        vocabulary_planes = list(config.active_planes or [])
        if config.use_firecrawl and "firecrawl" not in vocabulary_planes:
            vocabulary_planes.append("firecrawl")
        for plane in vocabulary_planes:
            domain = DOMAIN_KEYWORDS.get(plane)
            domain_counts[plane] = len(domain) if domain else 0
            effective = caller_set | {
                str(k).lower() for k in (domain or [])
            }
            per_plane_effective[plane] = len(effective)
            combined |= effective
        vocabulary = {
            "caller_keywords": len(caller),
            "default_keywords": len(DEFAULT_KEYWORDS),
            "domain_keywords": domain_counts,
            "per_plane_effective": per_plane_effective,
            "effective_vocabulary_size": len(combined),
            "effective_vocabulary_hash": hashlib.sha256(
                "\n".join(sorted(combined)).encode()
            ).hexdigest(),
        }
    except Exception as exc:  # provenance must never fail the scan
        logger.warning("instrument vocabulary unavailable: %s", exc)

    instrument = {"planes": planes, "vocabulary": vocabulary}
    if entity_filter_stats:
        instrument["entity_filter"] = entity_filter_stats
    return instrument


def compose_output_signals(passed: list, veil_report) -> list:
    """Compose a scan's output signals under the evidence-only Veil rule.

    Output signals are the Sentinel-passed set ONLY. Veil-held signals —
    including signals that reached the review threshold — stay held; they
    are never merged into the output. Under the evidence-only rule
    (operator ruling 2026-12-12, transition-veil-promotion-d25),
    ``veil_report.promoted_signals`` is always empty, and this function
    ignores it by construction: a future caller that re-adds a merge here
    would have to change this function, not a call site, and the tests
    assert the exclusion. Promotion happens only by an explicit governed
    transition (src/veil_promotion.py), never as a scan-output side effect.
    """
    return list(passed or [])


def _skipped_veil_report(scan_id: str) -> "VeilReport":
    """Veil report for a scan that must not advance Veil state.

    Veil #1 repair (2026-12-18): when ``veil_advance`` is False,
    run_veil is never called — no missed-scan TTL accrues, no holds
    are created, nothing expires. The report still carries the current
    held entries (read, not advanced) so routing counts reflect the
    untouched hold instead of an empty one.
    """
    from vara_veil_vault import load_veil_hold

    hold = load_veil_hold()
    held = [
        asdict(entry)
        for key, entry in hold.items()
        if not str(key).startswith("__terminal__:") and entry.status == "HELD"
    ]
    return VeilReport(
        veil_id=str(uuid.uuid4()),
        scan_id=scan_id,
        timestamp=datetime.datetime.utcnow().isoformat(),
        held_incoming=0,
        promoted=0,
        held_over=len(held),
        expired=0,
        promoted_signals=[],
        held_entries=held,
        review_due_signals=[],
    )


def _advance_veil(deferred: list, scan_id: str, config: VaraConfig, acquisition: dict, requested_planes: list):
    """Run Veil only when this scan is a FIR cycle (veil_advance=True).

    Fail closed: any caller that does not explicitly opt in gets the
    skipped report above, and Veil state on disk is untouched.
    """
    if not bool(getattr(config, "veil_advance", False)):
        return _skipped_veil_report(scan_id)
    return run_veil(
        deferred, scan_id,
        unobserved_planes=acquisition.get("failed_planes", []),
        observed_planes=[
            p for p in requested_planes
            if p not in set(acquisition.get("failed_planes", []))
        ],
    )


def run_vara_scan(config: VaraConfig) -> VaraScanReport:
    scan_id = str(uuid.uuid4())
    timestamp = datetime.datetime.utcnow().isoformat()
    config.config_hash = config.compute_hash()
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    config.scan_id = scan_id
    raw_signals, intake_errors = stage_intake(config)
    # Wired enrichment harvesters (priority APIs + differential watches):
    # additive, failure-isolated — their errors are recorded separately
    # and never become failed planes or fail the scan.
    enrichment_signals, enrichment_errors = stage_enrichment(config)
    raw_signals = list(raw_signals) + enrichment_signals
    enrichment_sources = []
    if config.enable_priority_harvesters:
        enrichment_sources += ["priority:arxiv", "priority:github"]
    if config.enable_differential_harvest:
        enrichment_sources.append("differential")
    requested_planes = list(config.active_planes or [])
    if config.use_firecrawl and "firecrawl" not in requested_planes:
        requested_planes.append("firecrawl")
    acquisition_status = (
        "PARTIAL_FAILURE" if intake_errors and raw_signals
        else "ACQUISITION_FAILURE" if intake_errors
        else "OBSERVED_SIGNALS" if raw_signals
        else "OBSERVED_NULL"
    )
    acquisition = {
        "status": acquisition_status,
        "requested_planes": requested_planes,
        "failed_planes": [error.split(":", 1)[0] for error in intake_errors],
        "errors": intake_errors,
        "signals_acquired": len(raw_signals),
        "enrichment_sources": enrichment_sources,
        "enrichment_signals": len(enrichment_signals),
        "enrichment_errors": enrichment_errors,
    }

    if not raw_signals:
        return VaraScanReport(
            scan_id=scan_id, scan_label=config.scan_label, timestamp=timestamp,
            config_hash=config.config_hash, keywords=config.keywords,
            active_planes=requested_planes, signals=[], clusters=[],
            drift_log=[], null_result=True,
            error="; ".join(intake_errors) if intake_errors else None,
            acquisition=acquisition,
            veil_advance=bool(getattr(config, "veil_advance", False)),
            clustering=_clustering_status(
                config, "not_run", "no signals harvested; clustering did not run"
            ),
        )

    normalized = []
    for s in raw_signals:
        if hasattr(s, "__dataclass_fields__"):
            normalized.append(asdict(s))
        elif isinstance(s, dict):
            normalized.append(s)
        else:
            normalized.append({"content": str(s), "novelty_score": 0.1, "plane": "tech"})

    drift_entries = []
    try:
        normalized, drift_entries = stage_drift(normalized, config, scan_id)
    except Exception as exc:  # port guard: drift persistence is CWD-relative
        logger.warning("stage_drift unavailable: %s", exc)
    normalized = stage_enrich_entities(normalized)

    entity_filter_stats = None
    pre_filter_plane_counts = None
    if config.target_entities:
        pre_filter_count = len(normalized)
        # Per-plane pre-filter counts: the entity stage's dropped signals
        # never enter the disposition-stamped set, so the instrument
        # needs these to report per-plane entity_dropped honestly.
        pre_filter_plane_counts = {}
        for _sig in normalized:
            if isinstance(_sig, dict):
                _p = _sig.get("plane") or "unknown"
                pre_filter_plane_counts[_p] = pre_filter_plane_counts.get(_p, 0) + 1
        normalized, entity_filter_stats = stage_entity_filter(
            normalized, config.target_entities
        )
        if not normalized:
            return VaraScanReport(
                scan_id=scan_id, scan_label=config.scan_label, timestamp=timestamp,
                config_hash=config.config_hash, keywords=config.keywords,
                active_planes=config.active_planes, signals=[], clusters=[],
                drift_log=drift_entries, null_result=True,
                routing={
                    "harvested": pre_filter_count,
                    "vault_bound": 0,
                    "veil_held": 0,
                    "veil_promoted": 0,
                    "states": {},
                    "entity_filter": entity_filter_stats,
                },
                entity_filter=entity_filter_stats,
                instrument=_build_instrument(
                    [], config, entity_filter_stats, pre_filter_plane_counts
                ),
                all_signals=[],
                acquisition=acquisition,
                veil_advance=bool(getattr(config, "veil_advance", False)),
                clustering=_clustering_status(
                    config,
                    "not_run",
                    "all signals dropped by entity filter; clustering did not run",
                ),
            )

    below_floor: list = []
    sentinel_reports: list = []
    if config.enable_dual_track:
        high, weak, below_floor = stage_dual_track(normalized, config)
        clustered_high, clusters_high, clustering_high = _call_stage_cluster(high, config)
        clustered_weak, clusters_weak, clustering_weak = _call_stage_cluster(weak, config)
        clustering_status = _merge_clustering_statuses(
            [clustering_high, clustering_weak]
        )
        clusters = clusters_high + clusters_weak
        clustered_high = _order_track(clustered_high)
        clustered_weak = _order_track(clustered_weak)
        sentinel_high = run_sentinel(clustered_high, scan_id, weak_track=False)
        sentinel_weak = run_sentinel(clustered_weak, scan_id, weak_track=True)
        sentinel_reports = [sentinel_high, sentinel_weak]
        handoff_high = sentinel_to_vault_handoff(sentinel_high)
        handoff_weak = sentinel_to_vault_handoff(sentinel_weak)
        passed = handoff_high["passed_signals"] + handoff_weak["passed_signals"]
        deferred = handoff_high["deferred_signals"] + handoff_weak["deferred_signals"]
        veil_report = _advance_veil(
            deferred, scan_id, config, acquisition, requested_planes,
        )
        output_signals = compose_output_signals(
            handoff_high["passed_signals"] + handoff_weak["passed_signals"], veil_report
        )
        sentinel_summary = {
            "high": {"passed": sentinel_high.passed, "blocked": sentinel_high.blocked,
                      "deferred": sentinel_high.deferred, "pruned": sentinel_high.pruned},
            "weak": {"passed": sentinel_weak.passed, "blocked": sentinel_weak.blocked,
                      "deferred": sentinel_weak.deferred, "pruned": sentinel_weak.pruned},
        }
        weak_out = clustered_weak
        clustered = clustered_high + clustered_weak
    else:
        clustered, clusters, clustering_status = _call_stage_cluster(normalized, config)
        sentinel_report = run_sentinel(clustered, scan_id)
        sentinel_reports = [sentinel_report]
        handoff = sentinel_to_vault_handoff(sentinel_report)
        veil_report = _advance_veil(
            handoff["deferred_signals"], scan_id, config, acquisition, requested_planes,
        )
        output_signals = compose_output_signals(handoff["passed_signals"], veil_report)
        sentinel_summary = {
            "sentinel_id": sentinel_report.sentinel_id,
            "passed": sentinel_report.passed, "blocked": sentinel_report.blocked,
            "deferred": sentinel_report.deferred, "pruned": sentinel_report.pruned,
        }
        weak_out = []

    # Defect C: record every harvested signal's disposition on the signal
    # itself. The same dict objects flow through every stage, so object
    # identity is the join key. Precedence under the evidence-only Veil
    # rule (operator ruling 2026-12-12): passed > veil_held (deferred,
    # still held) > blocked > pruned > below-floor pruned. There is no
    # "promoted" disposition in a scan: promotion happens only by an
    # explicit governed transition (src/veil_promotion.py), never as a
    # scan-output side effect. A held signal that reached the review
    # threshold keeps disposition "veil_held" and gains the flag
    # "veil_review_due": True, so the review queue can find it.
    passed_ids = {id(s) for r in sentinel_reports for s in r.passed_signals}
    deferred_ids = {id(s) for r in sentinel_reports for s in r.deferred_signals}
    blocked_ids = {id(s) for r in sentinel_reports for s in r.blocked_signals}
    pruned_ids = {id(s) for r in sentinel_reports for s in r.pruned_signals}
    review_due_sids = {
        s.get("signal_id")
        for s in (getattr(veil_report, "review_due_signals", []) or [])
        if isinstance(s, dict) and s.get("signal_id")
    }
    all_harvested = clustered + below_floor
    for sig in all_harvested:
        if not isinstance(sig, dict):
            continue
        if id(sig) in passed_ids:
            sig["disposition"] = "vault_bound"
        elif id(sig) in deferred_ids:
            sig["disposition"] = "veil_held"
        elif id(sig) in blocked_ids:
            sig["disposition"] = "blocked"
        elif id(sig) in pruned_ids:
            sig["disposition"] = "pruned"
        elif sig.get("track") == "below_floor":
            sig["disposition"] = "pruned"
        else:
            sig.setdefault("disposition", "harvested")
        if sig.get("signal_id") in review_due_sids:
            sig["veil_review_due"] = True
    # Counts are per identity: a signal_id appearing as twin dicts counts
    # once, under its reconciled disposition. Signals without a signal_id
    # count individually, as before.
    disposition_counts: dict = {}
    _counted_sids: set = set()
    for sig in all_harvested:
        if isinstance(sig, dict):
            sid = sig.get("signal_id")
            if sid:
                if sid in _counted_sids:
                    continue
                _counted_sids.add(sid)
            d = sig.get("disposition", "harvested")
            disposition_counts[d] = disposition_counts.get(d, 0) + 1

    # Instrument provenance (2026-11-06, Fault 3): per-plane flow counts
    # and the effective keyword vocabulary in force for this scan. Before
    # this, the report carried only global routing counts, so a whole
    # plane binding zero was invisible in the payload and cross-cycle
    # comparisons could not pin which vocabulary scored the harvest.
    instrument = _build_instrument(
        all_harvested, config, entity_filter_stats, pre_filter_plane_counts
    )

    report = VaraScanReport(
        scan_id=scan_id,
        scan_label=config.scan_label,
        timestamp=timestamp,
        config_hash=config.config_hash,
        keywords=config.keywords,
        active_planes=requested_planes,
        signals=output_signals,
        clusters=clusters,
        drift_log=drift_entries,
        null_result=len(clustered) == 0,
        sentinel=sentinel_summary,
        routing={
            "harvested": len(all_harvested),
            # Sentinel passage is output eligibility, not a Vault write.
            # This vendored runtime deliberately withholds the canonical
            # commit functions. Under the evidence-only Veil rule
            # (operator ruling 2026-12-12) Veil promotion is never scan
            # output: "veil_promoted" is always 0 in a scan report, and
            # review-due held signals are counted separately.
            "vault_bound": 0,  # Deprecated compatibility field; always zero.
            "sentinel_passed": len(passed) if config.enable_dual_track else sentinel_report.passed,
            "vault_committed": 0,
            "canonized": 0,
            "scan_output": len(output_signals),
            "veil_held": len(getattr(veil_report, "held_entries", []) or []),
            "veil_promoted": 0,  # Evidence-only rule: run_veil never promotes.
            "veil_review_due": len(getattr(veil_report, "review_due_signals", []) or []),
            "states": disposition_counts,
            **({"entity_filter": entity_filter_stats} if entity_filter_stats else {}),
        },
        entity_filter=entity_filter_stats,
        instrument=instrument,
        weak_signals=weak_out if config.enable_dual_track else None,
        all_signals=all_harvested,
        acquisition=acquisition,
        veil_advance=bool(getattr(config, "veil_advance", False)),
        error="; ".join(intake_errors) if intake_errors else None,
        clustering=clustering_status,
    )

    out_path = os.path.join(OUTPUT_DIR, f"scan_{scan_id[:8]}.json")
    with open(out_path, "w") as f:
        json.dump(asdict(report), f, indent=2, default=str)

    logger.info(
        "Scan complete: id=%s harvested=%d output=%d",
        scan_id[:8], len(normalized), len(output_signals),
    )
    return report

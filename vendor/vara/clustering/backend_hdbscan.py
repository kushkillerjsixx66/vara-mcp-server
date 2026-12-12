from __future__ import annotations

import numpy as np


class HDBSCANBackend:
    """HDBSCAN backend for normalized semantic embeddings.

    Failure contract (F-07): ``run`` still degrades to empty labels on
    failure so a backend fault never raises into the scan pipeline — but
    the failure is no longer silent. The last error is recorded on
    ``self.last_error`` so the adapter can stamp it on the scan report;
    a caller that only reads the returned labels still sees all-noise.
    """

    def __init__(self, config, logger):
        self.config = config
        self.logger = logger
        # Last exception string from run(), or None if the last run
        # succeeded. Read by vara_clustering/engine.py for the report.
        self.last_error = None
        try:
            import hdbscan
        except ImportError as exc:
            raise ImportError("pip install hdbscan") from exc

        self.clusterer = hdbscan.HDBSCAN(
            min_cluster_size=config.min_cluster_size,
            min_samples=config.min_samples,
            metric=config.metric,
            cluster_selection_epsilon=config.cluster_selection_epsilon,
            prediction_data=True,
        )

    def run(self, vectors):
        if vectors is None or len(vectors) == 0:
            return [], [], []
        try:
            vectors = np.asarray(vectors, dtype=np.float32)
            if vectors.ndim != 2 or vectors.shape[0] == 0:
                return [], [], []
            self.clusterer.fit(vectors)
            self.last_error = None
            return (
                self.clusterer.labels_.tolist(),
                self.clusterer.probabilities_.tolist(),
                self.clusterer.outlier_scores_.tolist(),
            )
        except Exception as exc:
            # Degrade to empty labels (all-noise downstream) but record
            # the failure so the adapter can stamp it on the scan report
            # instead of the failure being log-only (F-07).
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.logger.error("HDBSCAN failure: %s", exc)
            return [], [], []

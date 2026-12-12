"""Vara clustering package (HDBSCAN backend).

"Semantic" here means density clustering over embedding vectors — by
default the LightweightEmbeddingBackend, i.e. hashed unigram/bigram
tokens (256-dim, L2-normalized), NOT model embeddings. SentenceTransformer
is opt-in. This is not the canonical lexical clustering engine; which
engine is canonical is an open operator ruling (F-06, 2026-12-12).
"""
from .models import Cluster, ClusterResult
from .backend_hdbscan import HDBSCANBackend
from .engine import ClusteringEngine

__all__ = ["Cluster", "ClusterResult", "HDBSCANBackend", "ClusteringEngine"]

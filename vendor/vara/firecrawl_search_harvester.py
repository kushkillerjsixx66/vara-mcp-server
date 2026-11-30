"""Firecrawl search acquisition adapter for Vara.

Firecrawl is an acquisition provider, not an epistemic classification plane.
Returned records retain the ``firecrawl`` plane and enter Vara's existing
normalization, provenance, dual-track, Sentinel, and Veil pipeline.
"""
from __future__ import annotations

import hashlib
import logging
import os
from typing import Any

logger = logging.getLogger("vara.firecrawl")

try:
    import requests
except ImportError:  # pragma: no cover - exercised through dependency contract
    requests = None


def _digest(prefix: str, value: str, length: int = 16) -> str:
    return prefix + hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _relevance(keywords: list[str], title: str, content: str) -> float:
    """Return a transparent query-term coverage score in [0, 1]."""
    text = f"{title} {content}".casefold()
    terms = [str(term).strip().casefold() for term in (keywords or [])[:8] if str(term).strip()]
    if not terms:
        terms = ["ai", "agents", "mcp"]
    matched = sum(1 for term in terms if term in text)
    return round(matched / len(terms), 4)


def harvest_firecrawl(keywords: list, max_results: int = 15) -> list[dict[str, Any]]:
    """Search Firecrawl and return normalized acquisition records.

    Missing credentials, unavailable HTTP support, HTTP failures, and malformed
    responses raise so the caller can distinguish acquisition failure from a
    successful search that returned no qualifying results.
    """
    api_key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("FIRECRAWL_API_KEY is not configured")
    if requests is None:
        raise RuntimeError("requests is unavailable; install declared requirements")

    terms = [str(term).strip() for term in (keywords or []) if str(term).strip()]
    query = " ".join(terms[:8]) or "AI agents MCP"
    response = requests.post(
        "https://api.firecrawl.dev/v1/search",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={"query": query, "limit": max(1, min(int(max_results), 100))},
        timeout=20,
    )
    if response.status_code != 200:
        raise RuntimeError(f"Firecrawl search returned HTTP {response.status_code}")

    payload = response.json()
    items = payload.get("data", []) if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise RuntimeError("Firecrawl search response has no data list")

    records = []
    for item in items[:max_results]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        content = str(item.get("description") or item.get("markdown") or "").strip()[:500]
        if not title and not url:
            continue
        identity = f"{url}:{title}"
        records.append({
            "source_id": _digest("src:", identity),
            "signal_id": _digest("sig:", f"firecrawl:{title} {content}"[:2000]),
            "observation_id": _digest("obs:fc:", url, 12),
            "plane": "firecrawl",
            "title": title,
            "content": content,
            "url": url,
            # Search results do not reliably provide publication timestamps.
            # Do not invent freshness; Vara's downstream stages can treat 0.0
            # as unknown/lowest freshness until source time is available.
            "raw_velocity": 0.0,
            "relevance_score": _relevance(terms, title, content),
            "feed_tier": "main",
        })
    return records


def harvest_plane_firecrawl(keywords: list, **kwargs) -> list[dict[str, Any]]:
    return harvest_firecrawl(keywords, max_results=kwargs.get("max_results", 15))

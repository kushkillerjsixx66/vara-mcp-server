"""Scientific vocabulary union + per-feed intake logging.

Both items were in PR #48 and lost in its merge repair (`93076d0`,
which restored main's `vara_harvesters.py` after the stale-base push
clobbered it). Re-applied 2026-12-18 against current main.

- Scientific DOMAIN_KEYWORDS is the live 16-term list (98d130c) UNION
  the authored 24-term arXiv register (FIX-PLANE-BINDING-2026-11-06
  addendum). Union, not replace: the 24 alone drop "AI" / "quantum" /
  "biology", which the MIT feeds need.
- `_harvest_rss_plane` logs `harvest plane=X feed=Y fetched=N kept=M`
  per feed. FIR-031's scientific intake collapsed 948 -> 28 with no
  per-feed record, so the collapse could not be attributed to a feed.
"""
import logging
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "vendor" / "vara"))

import vara_harvesters as vh

LIVE_16 = {
    "AI", "machine learning", "robotics", "biology", "biotechnology",
    "bioinformatics", "genomics", "protein design", "materials science",
    "nanotechnology", "quantum", "fusion", "semiconductor",
    "energy storage", "battery", "space technology",
}

ARXIV_24 = {
    "preprint", "transformer", "attention mechanism", "diffusion model",
    "reinforcement learning", "neural network", "zero-shot", "few-shot",
    "ablation", "benchmark dataset", "differential privacy",
    "cryptography", "causal inference", "econometrics", "theorem",
    "convergence", "generalization", "robustness", "embedding",
    "tokenizer", "autoregressive", "probabilistic", "language model",
    "statistical significance",
}


def test_scientific_list_is_union_not_replace():
    sci = vh.DOMAIN_KEYWORDS["scientific"]
    assert set(sci) == LIVE_16 | ARXIV_24, set(sci) ^ (LIVE_16 | ARXIV_24)
    assert len(sci) == 40


def test_arxiv_register_terms_move_scientific_density():
    # A text using ONLY arXiv-register terms must score > 0 — before
    # the union it scored 0 against the live list.
    text = "zero-shot ablation benchmark dataset preprint differential privacy"
    assert vh._keyword_relevance(text, vh.DOMAIN_KEYWORDS["scientific"]) > 0


def test_live_terms_still_move_scientific_density():
    text = "AI quantum biology robotics"
    assert vh._keyword_relevance(text, vh.DOMAIN_KEYWORDS["scientific"]) > 0


def _entry(title, hours_ago=0):
    return {
        "title": title,
        "summary": title,
        "link": f"https://example.com/{title.replace(' ', '-')}",
        "published_parsed": time.localtime(time.time() - hours_ago * 3600),
    }


def test_per_feed_intake_logging(monkeypatch, caplog):
    feeds = {
        "https://example.com/a.xml": [
            _entry("fresh paper"),
            _entry("stale paper", hours_ago=200),  # outside the 168h sweep
        ],
        "https://example.com/b.xml": [],  # dead feed: fetched 0, kept 0
    }
    monkeypatch.setattr(vh, "_fetch_rss", lambda url, timeout=10: feeds[url])
    with caplog.at_level(logging.INFO, logger="vara.harvesters"):
        signals = vh._harvest_rss_plane(
            "persons", ["AI"], 168,
            extra_feeds=[
                ("https://example.com/a.xml", "feed_a", "main"),
                ("https://example.com/b.xml", "feed_b", "main"),
            ],
        )
    assert len(signals) == 1
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "harvest plane=persons feed=feed_a fetched=2 kept=1" in logged
    assert "harvest plane=persons feed=feed_b fetched=0 kept=0" in logged

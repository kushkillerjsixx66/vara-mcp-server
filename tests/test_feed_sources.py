"""Feed-source liveness — 2026-12-18 feed check.

The 2026-12-18 systematic check
(~/workspace/fir-032-diag/rss-atom-feed-check-2026-12-18.md) fetched all
54 endpoints the deployed server harvests with the harvester's own
User-Agent: 40 alive, 12 dead, 1 degraded (VentureBeat 429), 1 n/a
(Firecrawl POST-only). These tests pin the fix: no dead URL may remain
in RSS_SOURCES, and the replacements are the ones verified live that day.

Rules for the next feed death: replace the URL with one verified live
(status 200 + entries, harvester UA) in the same change, or drop the
feed and record the coverage loss in the PR body. Never leave a dead
URL listed as a live source — a harvester that returns [] on error
produces a silent zero, not a failed plane.
"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "vendor" / "vara"))

import vara_harvesters as vh

# The 12 dead endpoints from the 2026-12-18 check. None may appear in
# RSS_SOURCES again without a fresh live re-check.
DEAD_URLS = {
    "https://www.theverge.com/ai-artificial-intelligence/rss/index.xml",
    "https://news.mit.edu/rss/topic/artificial-intelligence",
    "https://arxiv.org/rss/cs.LG",
    "https://arxiv.org/rss/cs.CR",
    "https://arxiv.org/rss/econ",
    "https://news.mit.edu/rss/topic/science",
    "https://news.mit.edu/rss/topic/robotics",
    "https://www.wsj.com/xml/rss/3_7031.xml",
    "https://www.reddit.com/r/worldnews/.rss",
    "https://www.reddit.com/r/technology/.rss",
    "https://www.reddit.com/r/MachineLearning/.rss",
    "https://www.reddit.com/r/singularity/.rss",
}


def _all_feed_urls():
    return [
        url
        for feeds in vh.RSS_SOURCES.values()
        for (url, _feed_id, _tier) in feeds
    ]


def test_no_dead_url_in_rss_sources():
    live = set(_all_feed_urls())
    assert not (live & DEAD_URLS), f"dead URLs still listed: {live & DEAD_URLS}"


def test_social_is_mastodon_not_reddit():
    social = vh.RSS_SOURCES["social"]
    assert social, "social plane has no feeds"
    assert all("mastodon.social" in url for (url, _, _) in social)
    assert not any("reddit.com" in url for url in _all_feed_urls())


def test_arxiv_rss_only_live_categories():
    sci_urls = [url for (url, _, _) in vh.RSS_SOURCES["scientific"]]
    arxiv_rss = [u for u in sci_urls if "arxiv.org/rss/" in u]
    assert arxiv_rss == [
        "https://arxiv.org/rss/cs.AI",
        "https://arxiv.org/rss/cs.CL",
    ], arxiv_rss
    # cs.LG / cs.CR / econ are covered by the arXiv API priority
    # harvester, not by RSS — see the comment in RSS_SOURCES.


def test_mit_topic_feeds_replaced_by_legacy_xml():
    urls = _all_feed_urls()
    assert not any("news.mit.edu/rss/topic/" in u for u in urls)
    assert "https://news.mit.edu/topic/mitartificial-intelligence2-rss.xml" in urls
    assert "https://news.mit.edu/topic/mitrobotics-rss.xml" in urls
    assert "https://www.nature.com/nature.rss" in urls


def test_verge_and_wsj_replacements():
    urls = _all_feed_urls()
    assert "https://www.theverge.com/rss/index.xml" in urls
    assert not any("wsj.com" in u for u in urls)
    assert "https://www.cnbc.com/id/100003114/device/rss/rss.html" in urls


def test_mastodon_title_fallback(monkeypatch):
    """Title-less entries (Mastodon tag RSS has no <title>) get a title
    derived from the first 80 chars of plain-text content."""
    entry = {
        "title": "",
        "summary": "<p>Researchers show that a new open-weight model can "
        "be fine-tuned for agentic tool use with far less data than "
        "previously thought, raising fresh governance questions.</p>",
        "link": "https://mastodon.social/@example/123",
        "published_parsed": time.localtime(),
    }
    monkeypatch.setattr(vh, "_fetch_rss", lambda url, timeout=10: [entry])
    signals = vh._harvest_rss_plane("social", ["AI"], 168)
    # One signal per social feed (4 Mastodon tags), each carrying the
    # same stub entry — the point is the derived title, not the count.
    assert len(signals) == 4
    for sig in signals:
        assert sig.title.startswith("Researchers show that a new open-weight model")
        assert len(sig.title) <= 80
        assert "<" not in sig.title

"""Merit order + dropped-sample (2026-12-18 plane-loss fix).

Regression: FIR-028/029/030/031 output was 135, all tech, four cycles
running, while non-tech signals at novelty 0.626-1.000 pruned. Cause:
the Sentinel walked each track in harvest order (tech first) and its
G2 budget (100 high / 50 weak, soft limit 90%) filled with tech.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vendor" / "vara"))

import vara_scan


def _sig(plane, novelty, title="t"):
    return {"plane": plane, "novelty_score": novelty, "title": title,
            "content": "c", "signal_id": f"sig:{plane}:{novelty}"}


def test_order_track_reserve_then_novelty():
    # Tech floods first in harvest order; adjacent has the top novelty.
    signals = [_sig("tech", 0.20 + i * 0.001) for i in range(10)]
    signals += [_sig("adjacent_possible", 1.0), _sig("scientific", 0.83)]
    ordered = vara_scan._order_track(signals, reserve_per_plane=3)
    # Reserve: top 3 tech + top 1 adjacent + top 1 scientific, novelty-ordered.
    assert ordered[0]["plane"] == "adjacent_possible"
    assert ordered[1]["plane"] == "scientific"
    # Every plane present in input is represented in the first 5.
    assert {"tech", "adjacent_possible", "scientific"} <= {
        s["plane"] for s in ordered[:5]
    }
    # Remainder is novelty-descending.
    rest = ordered[5:]
    assert [s["novelty_score"] for s in rest] == sorted(
        [s["novelty_score"] for s in rest], reverse=True
    )
    # No signal lost or duplicated.
    assert len(ordered) == len(signals)
    assert len({s["signal_id"] for s in ordered}) == len(signals)


def test_order_track_empty_and_single_plane():
    assert vara_scan._order_track([]) == []
    only = [_sig("tech", 0.3), _sig("tech", 0.5)]
    assert [s["novelty_score"] for s in vara_scan._order_track(only)] == [0.5, 0.3]


def test_top_dropped_sample_per_plane_by_novelty():
    pre = [_sig("tech", 0.9), _sig("tech", 0.1), _sig("scientific", 0.8),
           _sig("scientific", 0.2), _sig("geopolitical", 0.7)]
    kept = [pre[1]]  # only the low-novelty tech signal kept
    sample = vara_scan._top_dropped_sample(pre, kept, per_plane=20)
    assert {s["plane"] for s in sample} == {"tech", "scientific", "geopolitical"}
    assert all(s["disposition"] == "entity_dropped" for s in sample)
    # Highest-novelty dropped signal per plane is present.
    assert sample[0]["novelty_score"] == 0.9
    # Kept signal is not in the sample.
    assert pre[1] not in sample
    # per_plane cap respected.
    many = [_sig("tech", 0.5 + i * 0.001) for i in range(30)]
    assert len(vara_scan._top_dropped_sample(many, [], per_plane=20)) == 20

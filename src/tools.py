"""
Tool implementations for Vara MCP Server.
Imports the operational Vara package and the local signal stores.
"""

from __future__ import annotations

import json
import sys
import datetime
from pathlib import Path
from typing import Any, Optional

from . import budget as budget_mod
from . import config
from . import durable
from . import governance as governance_mod
from . import lineage as lineage_mod
from . import request_context
from . import ssrf_guard
from .canonical_vara import govern_operational_report
from .canonical_veil import CanonicalVeilBoundaryAdapter

# Make the operational Vara package importable
if str(config.VARA_PACKAGE_PATH) not in sys.path:
    sys.path.insert(0, str(config.VARA_PACKAGE_PATH))


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default if default is not None else []
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return default if default is not None else []


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


def _budget_exhausted_payload(tier: str, decision: dict) -> dict:
    """Graceful refusal when the day's scan budget is spent.

    The refusal is itself a product surface: reads stay free, so the
    payload carries the current Veil watch list and the most recent scan
    — the caller leaves with intelligence, not a dead end — plus the
    route to full-depth access.
    """
    veil_snapshot: dict = {}
    try:
        veil = vara_get_veil_state({"include_trajectories": False})
        veil_snapshot = {
            "held_count": veil.get("held_count"),
            "held_entries": (veil.get("held_entries") or [])[:10],
        }
    except Exception:
        veil_snapshot = {}
    latest_scan = None
    try:
        listing = vara_list_scans({"limit": 1})
        if listing.get("scans"):
            latest_scan = listing["scans"][0]
    except Exception:
        latest_scan = None
    return {
        "error": (
            f"Scan budget exhausted for the {tier} tier today "
            f"({decision['used']}/{decision['limit']} used, "
            f"{decision['scope']} limit; resets at the next UTC midnight). "
            "Reads remain free and unlimited: vara_list_scans, vara_get_scan, "
            "vara_query_signals, vara_get_veil_state. Full-depth scans "
            "(168h sweep, all planes) run on a Full-Depth Key "
            f"($99/mo): {config.KEY_PURCHASE_URL} — keys are issued by the "
            f"operator after checkout ({config.BUDGET_CONTACT})."
        ),
        "scan_budget": {
            "tier": tier,
            "exhausted": True,
            "binding_scope": decision["scope"],
            "used_today": decision["used"],
            "daily_limit": decision["limit"],
            "date": decision["date"],
            "resets_at": f"{decision['date']}T24:00:00Z (next UTC midnight)",
        },
        "veil_state": veil_snapshot,
        "latest_scan": latest_scan,
        "published_reports": "https://liminaljermo.substack.com",
    }


# ─── TOOL: vara_run_scan ─────────────────────────────────────────────────────

def vara_run_scan(arguments: dict) -> dict:
    """Execute a full Real Vara scan."""
    try:
        from vara_scan import run_vara_scan, VaraConfig
    except ImportError as e:
        return {
            "error": f"Cannot import operational Vara package: {e}",
            "hint": "Set VARA_PACKAGE_PATH to the directory containing vara_scan.py",
        }

    keywords = arguments.get("keywords")
    if not keywords:
        try:
            from entity_watchlist import DEFAULT_SCAN_KEYWORDS

            keywords = list(DEFAULT_SCAN_KEYWORDS)
        except Exception:
            keywords = ["AI", "agentic", "compute"]

    # True entity targeting (operator directive 2026-10-23): when
    # target_entities is set, entity names join the harvest keywords, each
    # entity contributes its news domains (Google News query feed + any
    # verified official newsroom feed) to the harvest, and the vendor
    # pipeline keeps only signals that actually name a target entity.
    target_entities = arguments.get("target_entities") or []
    if not isinstance(target_entities, list):
        return {"error": "target_entities must be a list of entity names"}
    target_entities = [str(e).strip() for e in target_entities if str(e).strip()]
    if target_entities:
        keywords = list(keywords) + [e for e in target_entities if e not in keywords]
    planes = arguments.get("active_planes") or list(config.DEFAULT_PLANES)
    sweep = int(arguments.get("sweep_depth_hours") or config.DEFAULT_SWEEP_HOURS)
    # Canonical lineage is authority-bearing context and must be supplied by
    # the caller. MCP may validate/project identity and runtime state, but it
    # must never manufacture authoritative lineage.
    lineage = arguments.get("lineage")
    supervisor_identity = arguments.get("identity")
    supervisor_runtime = arguments.get("runtime_state")
    label = arguments.get("scan_label") or f"mcp_{datetime.datetime.utcnow().strftime('%Y%m%d_%H%M')}"

    # Defect A (SSRF guard): caller-supplied feeds are validated at this
    # boundary — and again at the vendor fetch site — before any fetch.
    # A rejected feed fails the scan closed; it is never fetched.
    for arg_key in ("extra_rss_feeds", "extra_substacks"):
        feeds = arguments.get(arg_key) or []
        if not isinstance(feeds, list):
            return {"error": f"{arg_key} must be a list of URLs"}
        for feed_url in feeds:
            # Substack entries are base URLs; the vendor appends "/feed".
            candidate = str(feed_url)
            if arg_key == "extra_substacks" and not candidate.rstrip("/").endswith("/feed"):
                candidate = candidate.rstrip("/") + "/feed"
            try:
                ssrf_guard.validate_url(candidate, caller_supplied=True)
            except ssrf_guard.SSRFError as e:
                return {
                    "error": f"SSRF guard rejected caller-supplied feed in {arg_key}: {e}",
                    "hint": "Feeds must be public http(s) URLs; configure VARA_FEED_HOST_ALLOWLIST / VARA_FEED_ALLOW_PRIVATE_HOSTS to widen access deliberately.",
                }

    cfg_kwargs = {
        "keywords": keywords,
        "sweep_depth_hours": sweep,
        "active_planes": planes,
        "scan_label": label,
        # Veil #1 repair (2026-12-18): veil_advance defaults False (fail
        # closed) — only a caller that explicitly opts in advances Veil
        # state. FIR cycles opt in via the pinned client; every other
        # caller (targeted, diagnostic, ad-hoc) gets no Veil advance.
        "veil_advance": bool(arguments.get("veil_advance", False)),
    }
    for key in (
        "enable_dual_track", "high_novelty_floor", "weak_novelty_floor",
        "plane_bind_floor",
        "enable_multi_timescale", "use_firecrawl",
        "enable_priority_harvesters", "enable_differential_harvest",
        "extra_rss_feeds", "extra_substacks",
    ):
        if key in arguments:
            cfg_kwargs[key] = arguments[key]

    if target_entities:
        from entity_watchlist import entity_feed_urls

        generated_feeds = entity_feed_urls(target_entities)
        for feed_url in generated_feeds:
            try:
                ssrf_guard.validate_url(feed_url, caller_supplied=True)
            except ssrf_guard.SSRFError as e:
                return {
                    "error": f"SSRF guard rejected entity feed: {e}",
                    "hint": "Entity feeds are generated server-side; configure VARA_FEED_HOST_ALLOWLIST to widen access deliberately.",
                }
        caller_feeds = list(cfg_kwargs.get("extra_rss_feeds") or [])
        cfg_kwargs["extra_rss_feeds"] = caller_feeds + [
            u for u in generated_feeds if u not in caller_feeds
        ]
        cfg_kwargs["target_entities"] = target_entities

    # Scan budget (operator ruling 2026-11-27): the harvest is the one
    # expensive operation, so it is the one gated operation. Tier caps are
    # applied (and announced) here, after all caller input is validated —
    # a request rejected above never consumes budget. See src/budget.py.
    budget_ctx = None
    budget_notices: list[str] = []
    if config.SCAN_BUDGET_ENABLED:
        resolved = budget_mod.resolve_tier(request_context.current_api_key())
        caller_id = budget_mod.caller_id_for(request_context.current_caller_ip())
        budget_planes = list(planes)
        if cfg_kwargs.get("use_firecrawl") and "firecrawl" not in budget_planes:
            budget_planes.append("firecrawl")
        sweep, planes, budget_notices = budget_mod.apply_caps(
            resolved["tier"], sweep, budget_planes
        )
        cfg_kwargs["sweep_depth_hours"] = sweep
        cfg_kwargs["active_planes"] = planes
        # Firecrawl is an acquisition plane for budget accounting too. If
        # the tier cap drops it, do not let the separate toggle append it
        # again downstream and bypass the plane limit.
        if cfg_kwargs.get("use_firecrawl"):
            cfg_kwargs["use_firecrawl"] = "firecrawl" in planes
        decision = budget_mod.reserve(resolved["tier"], resolved["key_id"], caller_id)
        if not decision["allowed"]:
            return _budget_exhausted_payload(resolved["tier"], decision)
        budget_ctx = {**resolved, "caller_id": caller_id}

    try:
        cfg = VaraConfig(**cfg_kwargs)
    except TypeError:
        # Older vendor VaraConfig without some optional fields: drop the
        # caller-feed kwargs (already SSRF-validated above) and retry.
        for key in ("extra_rss_feeds", "extra_substacks"):
            cfg_kwargs.pop(key, None)
        try:
            cfg = VaraConfig(**cfg_kwargs)
        except TypeError:
            cfg = VaraConfig(
            keywords=keywords,
            sweep_depth_hours=sweep,
            active_planes=planes,
            scan_label=label,
        )

    import vara_scan as vs
    import vara_veil_vault as vvv
    import entity_watchlist as ew
    import differential_harvest as dh

    # Ensure writable state root exists and is seeded from the package tree.
    # On Vercel /var/task is read-only; Veil/Vault/output must live under /tmp.
    config.ensure_writable_data_root()
    # Pull any prior durable archive into /tmp before the scan runs.
    durable.hydrate_from_durable()

    # Keep every stateful Vara component on the MCP-configured data root.
    # Without this, relative paths in the vendored modules can diverge from
    # the paths used by the MCP query tools in Vercel/serverless deployments.
    original_paths = {
        "output": getattr(vs, "OUTPUT_DIR", "vara_output"),
        "vault": getattr(vvv, "VAULT_PATH", "vault_signals.json"),
        "veil": getattr(vvv, "VEIL_HOLD_PATH", "veil_hold.json"),
        "watchlist": getattr(ew, "WATCHLIST_PATH", "entity_watchlist_state.json"),
        "drift": getattr(vs, "DRIFT_LOG_PATH", "vara_drift_log.json"),
        "differential": getattr(dh, "DIFFERENTIAL_STATE_PATH", "differential_state.json"),
    }
    vs.OUTPUT_DIR = str(config.OUTPUT_DIR)
    vvv.VAULT_PATH = str(config.VAULT_SIGNALS_PATH)
    vvv.VEIL_HOLD_PATH = str(config.VEIL_HOLD_PATH)
    ew.WATCHLIST_PATH = str(config.VARA_DATA_ROOT / "entity_watchlist_state.json")
    # PR #14 (Codex P2): the ported canonical stage_drift persists via
    # vara_scan.DRIFT_LOG_PATH; retarget it with the other state paths or
    # drift history silently never persists on read-only deployments.
    vs.DRIFT_LOG_PATH = str(config.VARA_DATA_ROOT / "vara_drift_log.json")
    # Wired enrichment harvesters (transition record
    # ~/workspace/lattice/transition-vara-wire-harvesters-2026-12-12.md):
    # the differential watch state lives on the same data root, so a
    # cold instance hydrates it from the durable backend instead of
    # re-reporting every watched URL as changed.
    dh.set_state_path(str(config.DIFFERENTIAL_STATE_PATH))

    try:
        report = run_vara_scan(cfg)
    except Exception:
        # The harvest never ran — the reservation is returned so a broken
        # scan does not burn the caller's day. (A scan that runs and
        # completes keeps its reservation even if its result is null.)
        if budget_ctx is not None:
            budget_mod.refund(
                budget_ctx["tier"], budget_ctx["key_id"], budget_ctx["caller_id"]
            )
        raise
    finally:
        vs.OUTPUT_DIR = original_paths["output"]
        vvv.VAULT_PATH = original_paths["vault"]
        vvv.VEIL_HOLD_PATH = original_paths["veil"]
        ew.WATCHLIST_PATH = original_paths["watchlist"]
        vs.DRIFT_LOG_PATH = original_paths["drift"]
        dh.set_state_path(original_paths["differential"])

    if hasattr(report, "__dataclass_fields__"):
        from dataclasses import asdict
        result = asdict(report)
    elif isinstance(report, dict):
        result = report
    else:
        result = {"raw": str(report)}

    # Veil #1 repair: record the scope flag on the result itself, so a
    # scan report is self-describing about whether it advanced Veil.
    result["veil_advance"] = bool(arguments.get("veil_advance", False))

    # Defect C: stamp per-signal provenance (source / retrieved_at /
    # disposition / content_hash), build all_signals + signal_lineage, then
    # govern — governance projects the signal lineage into canonical form.
    result = lineage_mod.enrich_report(result)
    # Runtime governance stage (operator diagnosis 2026-12-10): evaluate
    # every harvested signal against G1/G2/G3 in the runtime, before the
    # canonical projection. Disposition records, governed clusters, and
    # the attention-budget accounting travel with the report; the vendor
    # routing disposition is preserved as provenance, not as the verdict.
    result = governance_mod.govern_signals(result)
    # Promotion is a real check now, reachable only through a recorded
    # governed decision (operator ruling 2026-12-12, evidence-only Veil
    # rule): the ledger path is passed so promotion_allowed can consult
    # it. Without a recorded decision it stays False.
    result = govern_operational_report(
        result,
        lineage,
        promotion_decisions_path=str(
            config.VARA_DATA_ROOT / "veil_promotion_decisions.json"
        ),
    )
    # Gate honesty (audit F-04): the Dec 8 adapter and Dec 10 governance
    # stage run AFTER scan output is fixed. They are annotation layers,
    # not gates — they do not veto, re-decide, or re-gate Veil or
    # Sentinel dispositions. The report says so explicitly, so their
    # presence cannot be misread as gating. Moving a real gate before
    # output_signals is fixed is a separate architectural change.
    result["canonical_conformance"] = result.setdefault("canonical_conformance", {})
    result["canonical_conformance"]["governance_stage"] = (
        "annotation_only: runs after scan output is fixed; "
        "does not gate, veto, or re-decide Veil or Sentinel dispositions"
    )
    if supervisor_identity and supervisor_runtime:
        veil = CanonicalVeilBoundaryAdapter()
        valid, errors = veil.validate(supervisor_identity, supervisor_runtime)
        result["canonical_conformance"]["veil_boundary"] = {
            "authority": "canonical_veil",
            "adapter_only": True,
            "valid": valid,
            "errors": errors,
        }
        if valid and lineage:
            veil_context = veil.context(
                supervisor_identity,
                supervisor_runtime,
                lineage=lineage,
            )
            from .canonical_vara import CanonicalVaraSupervisorAdapter
            supervisor = CanonicalVaraSupervisorAdapter()
            result["canonical_conformance"]["epistemic_state"] = supervisor.emit({
                "identity": veil_context["identity"],
                "runtime": veil_context["runtime"],
                "lineage": lineage,
            })
        elif valid:
            result["canonical_conformance"]["epistemic_state"] = {
                "status": "not_emitted",
                "reason": "caller-supplied canonical lineage is required",
                "authority": "canonical_veil",
            }

    if budget_ctx is not None:
        result["scan_budget"] = {
            **budget_mod.status(
                budget_ctx["tier"], budget_ctx["key_id"], budget_ctx["caller_id"]
            ),
            "notices": budget_notices,
        }
        # Caller identity travels with the scan record (truncated hashes
        # only, per budget.py's privacy rule: sha256(key)[:12],
        # sha256(ip)[:16], "unknown" with no IP). The id is computed for
        # budgeting on every scan and was previously discarded, which is
        # why a past scan could not be attributed to any caller. The
        # report dict is both the response and the archived file
        # (persist_scan_report below), so this stamps both.
        result["caller"] = {
            "tier": budget_ctx["tier"],
            "key_id": budget_ctx["key_id"],
            "caller_id": budget_ctx["caller_id"],
        }
    elif not config.SCAN_BUDGET_ENABLED:
        # The gate can be disabled by configuration, but never silently
        # (audit 2026-12-03): every ungated scan result says so.
        result["scan_budget"] = {
            "enabled": False,
            "notices": [
                "scan budget gate DISABLED by configuration "
                "(VARA_SCAN_BUDGET_ENABLED=0); this scan was not budget-gated"
            ],
        }

    if arguments.get("generate_fir"):
        # A scan run inside the free tier reports back as an FFIR — the
        # free report shape travels with the tier that produced the scan.
        if budget_ctx is not None and budget_ctx["tier"] == "anonymous":
            result["field_intel_report"] = _render_ffir_from_report(result, arguments)
        else:
            result["field_intel_report"] = _render_fir_from_report(result, arguments)

    # Dual-write: local /tmp is hot cache; durable backend (Blob preferred) is the archive.
    try:
        scan_id = str(result.get("scan_id") or "")
        short = scan_id.replace("-", "")[:8]
        local_path = config.OUTPUT_DIR / f"scan_{short}.json"
        # Ensure the full report is on disk even if the vendor writer used a different name.
        if not local_path.exists() and scan_id:
            _save_json(local_path, result)
        result["durable_archive"] = durable.persist_scan_report(result, local_path if local_path.exists() else None)
        result["durable_state"] = durable.persist_state_files()
    except Exception as e:
        result["durable_archive"] = {"persisted": False, "error": str(e)}

    return result


# ─── TOOL: vara_list_scans ───────────────────────────────────────────────────

def vara_list_scans(arguments: dict) -> dict:
    config.ensure_writable_data_root()
    hydrate = durable.hydrate_from_durable()
    limit = int(arguments.get("limit") or 20)
    since = arguments.get("since")
    label_contains = (arguments.get("label_contains") or "").lower()

    by_id: dict[str, dict] = {}

    # Local files
    if config.OUTPUT_DIR.exists():
        for path in sorted(config.OUTPUT_DIR.glob("scan_*.json"), reverse=True):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                continue
            sid = data.get("scan_id") or path.name
            by_id[str(sid)] = {
                "scan_id": data.get("scan_id"),
                "scan_label": data.get("scan_label"),
                "timestamp": data.get("timestamp"),
                "config_hash": data.get("config_hash"),
                "active_planes": data.get("active_planes"),
                "signal_count": len(data.get("signals") or []),
                "null_result": data.get("null_result"),
                "file": path.name,
                "source": "local",
            }

    # Durable index fills gaps (and survives /tmp loss)
    for entry in durable.list_durable_scans(limit=200):
        sid = str(entry.get("scan_id") or entry.get("file") or "")
        if not sid or sid in by_id:
            continue
        by_id[sid] = {**entry, "source": "durable"}

    scans = list(by_id.values())
    scans.sort(key=lambda m: m.get("timestamp") or "", reverse=True)

    filtered = []
    for meta in scans:
        if since and (meta.get("timestamp") or "") < since:
            continue
        if label_contains and label_contains not in (meta.get("scan_label") or "").lower():
            continue
        filtered.append(meta)
        if len(filtered) >= limit:
            break

    return {
        "scans": filtered,
        "count": len(filtered),
        "durable": {"enabled": durable.enabled(), **hydrate},
    }


# ─── TOOL: vara_get_scan ─────────────────────────────────────────────────────

def vara_get_scan(arguments: dict) -> dict:
    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    scan_id = (arguments.get("scan_id") or "").strip()
    if not scan_id:
        return {"error": "scan_id is required"}

    include_signals = arguments.get("include_signals", True)

    # Verified resolution (audit 2026-12-03): a prefix is a search key,
    # never a proof of identity. Every candidate's own scan_id is checked
    # against the requested ID; an exact match wins; a unique prefix match
    # resolves; multiple matches are an ambiguity error, never a silent
    # first-hit return.
    def _verified_local_matches() -> list[dict]:
        matches: list[dict] = []
        if not config.OUTPUT_DIR.exists():
            return matches
        prefix = scan_id[:8]
        paths = list(config.OUTPUT_DIR.glob(f"scan_{prefix}*.json"))
        if not paths:
            paths = list(config.OUTPUT_DIR.glob("scan_*.json"))
        for path in paths:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except Exception:
                continue
            rid = str(loaded.get("scan_id") or "")
            if rid == scan_id:
                return [loaded]
            if rid.startswith(scan_id):
                matches.append(loaded)
        return matches

    local_matches = _verified_local_matches()
    if len(local_matches) > 1:
        return {
            "error": f"Ambiguous scan_id '{scan_id}': matches "
                     f"{len(local_matches)} scans; supply the full ID",
            "candidates": [str(m.get("scan_id")) for m in local_matches],
        }

    data = local_matches[0] if local_matches else None
    if data is None:
        data = durable.fetch_durable_scan(scan_id)
        if data and data.get("scan_id"):
            # Cache into /tmp for subsequent local reads
            try:
                short = str(data["scan_id"]).replace("-", "")[:8]
                _save_json(config.OUTPUT_DIR / f"scan_{short}.json", data)
            except OSError:
                pass

    if not data:
        durable_ids = durable.find_durable_scan_ids(scan_id)
        if len(durable_ids) > 1:
            return {
                "error": f"Ambiguous scan_id '{scan_id}': matches "
                         f"{len(durable_ids)} archived scans; supply the full ID",
                "candidates": durable_ids,
            }
        return {
            "error": f"No scan found matching '{scan_id}'",
            "durable_enabled": durable.enabled(),
        }

    if not include_signals:
        data = {k: v for k, v in data.items() if k != "signals"}
        data["signals_omitted"] = True

    return data


# ─── TOOL: vara_query_signals ────────────────────────────────────────────────

def vara_query_signals(arguments: dict) -> dict:
    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    vault = _load_json(config.VAULT_SIGNALS_PATH, [])
    results = []

    plane = arguments.get("plane")
    min_nov = arguments.get("min_novelty")
    entity = (arguments.get("entity") or "").lower()
    since = arguments.get("since")
    until = arguments.get("until")
    origin = arguments.get("origin") or "any"
    canonized_only = bool(arguments.get("canonized_only"))
    limit = int(arguments.get("limit") or 50)

    for entry in vault:
        sig = entry.get("signal") or {}
        if plane and sig.get("plane") != plane:
            continue
        if min_nov is not None and float(sig.get("novelty_score") or 0) < float(min_nov):
            continue
        if entity:
            blob = f"{sig.get('title','')} {sig.get('content','')} {entry.get('source_id','')}".lower()
            if entity not in blob:
                continue
        committed = entry.get("committed_at") or ""
        if since and committed < since:
            continue
        if until and committed > until:
            continue
        if origin != "any" and entry.get("origin") != origin:
            continue
        if canonized_only and not entry.get("canonized"):
            continue
        results.append(entry)
        if len(results) >= limit:
            break

    out = {"count": len(results), "signals": results}

    if arguments.get("include_veil_hold"):
        hold = _load_json(config.VEIL_HOLD_PATH, {})
        out["veil_hold_count"] = len(hold) if isinstance(hold, dict) else 0
        out["veil_hold_sample"] = list(hold.values())[:10] if isinstance(hold, dict) else []

    return out


# ─── TOOL: vara_get_veil_state ───────────────────────────────────────────────

def vara_get_veil_state(arguments: dict) -> dict:
    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    hold = _load_json(config.VEIL_HOLD_PATH, {})
    trajectories = _load_json(config.VEIL_TRAJECTORIES_PATH, {})

    plane = arguments.get("plane")
    signal_id = arguments.get("signal_id")

    all_entries = list(hold.values()) if isinstance(hold, dict) else []
    lifecycle_counts = {
        "HELD": sum(1 for entry in all_entries if entry.get("status", "HELD") == "HELD"),
        "PROMOTED": sum(1 for entry in all_entries if entry.get("status") == "PROMOTED"),
        "GOVERNED_PROMOTED": sum(1 for entry in all_entries if entry.get("status") == "GOVERNED_PROMOTED"),
        "EXPIRED": sum(1 for entry in all_entries if entry.get("status") == "EXPIRED"),
    }
    # Legacy auto-promotions: promoted under the retired rule, awaiting
    # disposition through the review queue — never grandfathered.
    legacy_count = sum(
        1 for entry in all_entries
        if entry.get("legacy_promotion") or entry.get("status") == "PROMOTED"
    )
    entries = [entry for entry in all_entries if entry.get("status", "HELD") == "HELD"]
    if plane:
        entries = [entry for entry in entries if (entry.get("signal") or {}).get("plane") == plane]
    if signal_id:
        entries = [entry for entry in entries if entry.get("signal_id") == signal_id or entry.get("source_id") == signal_id]

    from .veil_promotion import state_source

    source = state_source(hold if isinstance(hold, dict) else {})
    result = {
        "held_count": len(entries),
        "held_entries": entries[:100],
        "lifecycle_counts": lifecycle_counts,
        "legacy_promoted_awaiting_review": legacy_count,
        # F-03 honesty: a seed replay is labelled as one, not presented
        # as current state. "seeded" means every entry is the August
        # 2026 package seed; "live" means scans have advanced the state.
        "state_source": source["source"],
        "state_source_note": source["note"],
    }
    if arguments.get("include_trajectories", True):
        result["trajectories"] = trajectories
    return result


# ─── TOOL: vara_veil_review_queue ────────────────────────────────────────────
# Governed promotion path (operator ruling 2026-12-12, first-class
# deliverable — see src/veil_promotion.py). Read-only: lists held
# signals due for a governed decision, with full observation history,
# plus legacy auto-promotions awaiting disposition.

def vara_veil_review_queue(arguments: dict) -> dict:
    from .veil_promotion import review_queue, state_source

    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    hold = _load_json(config.VEIL_HOLD_PATH, {})
    hold = hold if isinstance(hold, dict) else {}
    queue = review_queue(hold)
    plane = arguments.get("plane")
    if plane:
        queue = [item for item in queue if item.get("plane") == plane]
    signal_id = arguments.get("signal_id")
    if signal_id:
        queue = [item for item in queue if item.get("signal_id") == signal_id]
    source = state_source(hold)
    return {
        "review_queue_count": len(queue),
        "review_queue": queue,
        "legacy_promoted_awaiting_review": sum(
            1 for item in queue if item.get("legacy_promotion")
        ),
        "state_source": source["source"],
        "state_source_note": source["note"],
        "rule": (
            "Evidence-only Veil (operator ruling 2026-12-12): recurrence "
            "is a trigger for review, never a promotion. Promotion happens "
            "only via vara_veil_decide, by explicit governed decision."
        ),
    }


# ─── TOOL: vara_veil_decide ──────────────────────────────────────────────────
# The explicit governed transition. One recorded decision per call:
# promote | demote | expire. Requires a named reviewer, a reason, and
# confirm=True. No Vault commit is executed here under any decision.

def vara_veil_decide(arguments: dict) -> dict:
    from .veil_promotion import decide

    if not arguments.get("confirm"):
        return {
            "error": (
                "vara_veil_decide requires confirm=True: a governed Veil "
                "transition must be an explicit, confirmed act"
            ),
            "decision": arguments.get("decision"),
            "signal_id": arguments.get("signal_id"),
        }
    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    record = decide(
        str(arguments.get("signal_id") or ""),
        str(arguments.get("decision") or ""),
        str(arguments.get("reviewer") or ""),
        str(arguments.get("reason") or ""),
        hold_path=str(config.VEIL_HOLD_PATH),
        decisions_path=str(config.VARA_DATA_ROOT / "veil_promotion_decisions.json"),
        commit_decision=str(arguments.get("commit_decision") or "no_commit"),
        review_by=arguments.get("review_by"),
        resume_condition=arguments.get("resume_condition"),
    )
    try:
        durable.persist_state_files()
    except Exception:
        pass
    return {"decision": record, "persisted": True}


# ─── TOOL: vara_veil_compact ─────────────────────────────────────────────────
# Tombstone compaction. Dry-run by default; removal only with
# confirm=True, a named reviewer, and a reason — and only for terminal
# tombstones with a recorded disposition decision. Removed entries are
# archived first (reversibility).

def vara_veil_compact(arguments: dict) -> dict:
    from .veil_promotion import compact_tombstones

    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    result = compact_tombstones(
        hold_path=str(config.VEIL_HOLD_PATH),
        decisions_path=str(config.VARA_DATA_ROOT / "veil_promotion_decisions.json"),
        archive_path=str(config.VARA_DATA_ROOT / "veil_tombstone_archive.json"),
        reviewer=str(arguments.get("reviewer") or ""),
        reason=str(arguments.get("reason") or ""),
        dry_run=not bool(arguments.get("confirm")),
        confirm=bool(arguments.get("confirm")),
    )
    if not result.get("dry_run"):
        try:
            durable.persist_state_files()
        except Exception:
            pass
    return result


# ─── TOOL: vara_veil_restore ─────────────────────────────────────────────────
# Governed Veil #1 repair (2026-12-18). Re-holds EXPIRED tombstones
# killed by the Dec 18 diagnostic scans and purges diagnostic-origin
# holds, in the decide()/compact_tombstones() pattern: reviewer +
# reason required, dry-run by default (writes nothing), decision
# ledger written BEFORE state in execute mode, fail-closed on any
# mismatch with live tombstones. The 183 legacy PROMOTED tombstones
# are never touched. Execution itself happens later, after merge +
# redeploy, via dry-run first and a fresh gate + operator ruling.

def vara_veil_restore(arguments: dict) -> dict:
    from .veil_promotion import restore_veil

    config.ensure_writable_data_root()
    durable.hydrate_from_durable()
    signal_ids = arguments.get("signal_ids")
    if signal_ids is None:
        signal_ids = arguments.get("explicit_signal_ids")
    result = restore_veil(
        hold_path=str(config.VEIL_HOLD_PATH),
        decisions_path=str(config.VARA_DATA_ROOT / "veil_promotion_decisions.json"),
        reviewer=str(arguments.get("reviewer") or ""),
        reason=str(arguments.get("reason") or ""),
        diagnostic_scan_ids=list(arguments.get("diagnostic_scan_ids") or []),
        dry_run=bool(arguments.get("dry_run", True)),
        explicit_signal_ids=list(signal_ids) if signal_ids is not None else None,
    )
    if not result.get("dry_run"):
        # Persist loudly: a restore that returns success while its
        # state evaporates is worse than a failure. (Live Dec 25:
        # the execute returned 171/43 with a decision_id while the
        # persist wrote back the old state; two read-backs showed
        # HELD 43 / EXPIRED 583 unchanged.)
        try:
            persist_status = durable.persist_state_files()
        except Exception as e:
            raise ValueError(
                "restore persisted locally but durable persist failed: "
                f"{type(e).__name__}: {e}"
            )
        result["persist"] = persist_status
        written = ("veil_hold.json", "veil_promotion_decisions.json")
        bad = {
            name: outcome
            for name, outcome in (persist_status.get("files") or {}).items()
            if name in written and outcome != "ok"
        }
        if persist_status.get("reason") or bad:
            raise ValueError(
                "restore persisted locally but durable persist incomplete: "
                f"{persist_status}"
            )
    return result


# ─── TOOL: vara_generate_fir ─────────────────────────────────────────────────

def _render_fir_from_report(report: dict, arguments: dict) -> str:
    """Minimal Operator-Tier FIR renderer."""
    series = arguments.get("series") or "FIR-XXX"
    baseline = arguments.get("baseline") or "prior"
    ts = report.get("timestamp") or datetime.datetime.utcnow().isoformat()
    planes = ", ".join(report.get("active_planes") or [])
    signals = report.get("signals") or []
    null = report.get("null_result", False)
    conformance = report.get("canonical_conformance") or {}
    lineage_verified = conformance.get("lineage_verified") is True
    promotion_eligible = (
        conformance.get("promotion_allowed") is True and lineage_verified
    )
    promotion_status = (
        "ELIGIBLE (NOT EXECUTED)" if promotion_eligible else "BLOCKED"
    )

    lines = [
        f"FIELD INTEL REPORT  ·  SERIES {series}  ·  VARA:SCAN INTELLIGENCE LAYER",
        "",
        f"FIELD INTEL REPORT {series}",
        f"VARA:SCAN CYCLE {report.get('scan_id','')[:8]}  |  Issued: {ts}",
        "",
        "Classification: Operator-Tier Intelligence Brief",
        f"Baseline: {baseline}",
        "",
        "SECTION 01 — EXECUTIVE SUMMARY",
        f"  Scan label: {report.get('scan_label')}",
        f"  Active planes: {planes}",
        f"  Signals returned: {len(signals)}  |  Null result: {null}",
        f"  Config hash: {report.get('config_hash')}",
        f"  Caller-supplied lineage: {'VERIFIED' if lineage_verified else ('PRESENT / UNVERIFIED' if conformance.get('lineage_present') else 'MISSING')}",
        f"  Promotion eligibility: {promotion_status}",
    ]
    governance = report.get("governance") or {}
    if governance:
        counts = governance.get("counts") or {}
        budget = governance.get("attention_budget") or {}
        lines += [
            f"  Runtime governance ({governance.get('evaluator')}): "
            f"PASS {counts.get('PASS', 0)} | DEFER {counts.get('DEFER', 0)} | "
            f"SOFT_BLOCK {counts.get('SOFT_BLOCK', 0)} | BLOCK {counts.get('BLOCK', 0)}",
            f"  Attention budget: {budget.get('charged')} charged of "
            f"{budget.get('total')} ({budget.get('remaining')} remaining)",
            f"  Governed clusters: {len(report.get('governed_clusters') or [])} "
            "(PASS signals only; deferred/blocked held in named sets)",
        ]
    lines += [
        "",
        "SECTION 02 — TARGET NODE DELTA REGISTRY",
        "  (Populate from high-novelty / entity signals in full implementation)",
        "",
        "SECTION 05 — EMERGENT SIGNALS",
    ]
    for i, s in enumerate(signals[:12], 1):
        title = (s.get("title") or s.get("content") or "")[:120]
        plane = s.get("plane", "?")
        nov = s.get("novelty_score", 0)
        governed = s.get("governed_disposition") or "UNGOVERNED"
        lines.append(f"  {i}. [{plane}] nov={nov:.3f} [{governed}]  {title}")

    lines += [
        "",
        "SECTION 08 — SIGNAL CONTINUITY — CARRY-FORWARD TO NEXT CYCLE",
        "  Review Veil hold and weak-signal trajectories before next cycle.",
        "",
        f"VARA:SCAN {report.get('scan_id','')[:8]} · COMPILED BY OPERATOR INTELLIGENCE LAYER",
    ]
    return "\n".join(lines)


def _render_ffir_from_report(report: dict, arguments: dict) -> str:
    """Free Field Intel Report (FFIR) — the free tier's report shape.

    Deliberately bounded: observed signals only, top 8, no inference, no
    cross-cycle tracking, no contradiction resolution. That restraint is
    the product boundary — the full FIR's value is the governed
    interpretation layer, and the FFIR says so on its face.
    """
    ts = report.get("timestamp") or datetime.datetime.utcnow().isoformat()
    planes = ", ".join(report.get("active_planes") or [])
    signals = report.get("signals") or []
    null = report.get("null_result", False)

    lines = [
        "FREE FIELD INTEL REPORT  ·  VARA:SCAN INTELLIGENCE LAYER",
        "",
        f"FFIR  ·  Scan {(report.get('scan_id') or '')[:8]}  |  Issued: {ts}",
        "",
        "Classification: Free-tier brief. Observed signals only — this "
        "report lists what one scan found; it does not interpret it.",
        f"Scan label: {report.get('scan_label')}",
        f"Active planes: {planes}",
        f"Signals returned: {len(signals)}  |  Null result: {null}",
        "",
        "SECTION 01 — TOP SIGNALS (OBSERVED)",
    ]
    for i, s in enumerate(signals[:8], 1):
        title = (s.get("title") or s.get("content") or "")[:120]
        plane = s.get("plane", "?")
        nov = s.get("novelty_score", 0)
        lines.append(f"  {i}. [{plane}] nov={nov:.3f}  {title}")
    if len(signals) > 8:
        lines.append(f"  … and {len(signals) - 8} more signals in the full scan record.")
    if null:
        lines.append("  (Null result: the scan completed and observed no qualifying signals.)")

    lines += [
        "",
        "SECTION 02 — WHAT THE FULL REPORT ADDS",
        "  A Field Intel Report (FIR) is built from a full-depth scan "
        "(168h sweep, all planes) and adds the governed interpretation "
        "layer: weak-signal identification, confidence and uncertainty, "
        "contradiction resolution, cross-cycle continuity, and "
        "evidence-linked conclusions. It is produced per engagement, not "
        "self-serve.",
        f"  Full-depth scans run on a Full-Depth Key ($99/mo): {config.KEY_PURCHASE_URL}",
        f"  Full reports (engagements) and key support: {config.BUDGET_CONTACT}",
        "  Published examples: https://liminaljermo.substack.com",
        "",
        f"VARA:SCAN {(report.get('scan_id') or '')[:8]} · FREE FIELD INTEL REPORT",
    ]
    return "\n".join(lines)


def vara_generate_fir(arguments: dict) -> dict:
    scan_id = arguments.get("scan_id")
    if not scan_id:
        return {"error": "scan_id is required for FIR generation in this version"}

    report = vara_get_scan({"scan_id": scan_id, "include_signals": True})
    # Successful scan reports carry an "error": None field, so presence of
    # the key is not an error signal — check the value. (The presence check
    # made this tool return the full scan report instead of the FIR.)
    if report.get("error"):
        return report

    # Tier boundary (operator ruling 2026-11-27): the free tier's report
    # is the FFIR. Anonymous callers receive the FFIR whatever format
    # they ask for — with a notice when they asked for the full format —
    # while keyed callers get the format they requested.
    requested = arguments.get("format") or "operator_tier"
    resolved = budget_mod.resolve_tier(request_context.current_api_key())
    if resolved["tier"] == "anonymous" and requested != "lightweight":
        out = {
            "format": "free",
            "scan_id": report.get("scan_id"),
            "markdown": _render_ffir_from_report(report, arguments),
        }
        if requested == "operator_tier":
            out["format_notice"] = (
                "The full operator_tier FIR is the keyed/engagement tier. "
                "This is a Free Field Intel Report (FFIR): observed signals "
                "only, no interpretation layer. Full-Depth Key ($99/mo): "
                f"{config.KEY_PURCHASE_URL}. Full reports: "
                f"{config.BUDGET_CONTACT}."
            )
        return out

    markdown = _render_fir_from_report(report, arguments)
    return {
        "format": requested,
        "scan_id": report.get("scan_id"),
        "markdown": markdown,
    }


# ─── Dispatcher ──────────────────────────────────────────────────────────────

TOOL_HANDLERS = {
    "vara_run_scan": vara_run_scan,
    "vara_list_scans": vara_list_scans,
    "vara_get_scan": vara_get_scan,
    "vara_query_signals": vara_query_signals,
    "vara_get_veil_state": vara_get_veil_state,
    "vara_veil_review_queue": vara_veil_review_queue,
    "vara_veil_decide": vara_veil_decide,
    "vara_veil_compact": vara_veil_compact,
    "vara_veil_restore": vara_veil_restore,
    "vara_generate_fir": vara_generate_fir,
}


def call_tool(name: str, arguments: dict) -> Any:
    handler = TOOL_HANDLERS.get(name)
    if not handler:
        return {"error": f"Unknown tool: {name}"}
    try:
        return handler(arguments or {})
    except Exception as e:
        return {"error": str(e), "tool": name}

"""Vara MCP Server using the official MCP Streamable HTTP transport."""

from __future__ import annotations

import contextlib
from typing import Annotated, Any, Literal

from pydantic import Field

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html
from fastapi.responses import HTMLResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from . import config
    from . import request_context
    from . import tools as _tools_data
    from .tools import call_tool
except ImportError:
    # Direct execution (python src/server.py) has no package context for the
    # relative imports above. Put the project root on the path and import as
    # the src package instead, so the file runs the same way it is imported
    # by the Vercel entry (api/index.py) and by python -m src.server.
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from src import config
    from src import request_context
    from src import tools as _tools_data
    from src.tools import call_tool


# DNS-rebinding protection is kept enabled. The public Vercel hostname must be
# explicitly allowed; an empty allowed_hosts list rejects every external Host.
# Host validation is the rebinding defense and stays narrow. Origins are a
# separate question: this server is unauthenticated and carries no ambient
# credentials (no cookies, no sessions to ride), so Origin checks protect
# nothing here — but leaving allowed_origins empty made the SDK reject EVERY
# browser-context client (web playgrounds, inspectors) with 403 while the
# CORS layer advertised "*". The list below names the real browser surfaces
# (Glama's playground/gateway, this deployment's own origin, local dev and
# inspector origins) and is deliberately extensible: add an origin when a
# new browser client appears. Native MCP clients send no Origin and were
# never affected.
_TRANSPORT_SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[
        "localhost",
        "localhost:*",
        "127.0.0.1",
        "127.0.0.1:*",
        "vara-mcp-server.vercel.app",
        "vara-mcp-server.vercel.app:*",
    ],
    allowed_origins=[
        "https://glama.ai",
        "https://www.glama.ai",
        "https://vara-mcp-server.vercel.app",
        "http://localhost:*",
        "https://localhost:*",
        "http://127.0.0.1:*",
        "https://127.0.0.1:*",
    ],
)

mcp = FastMCP(
    "vara-mcp",
    instructions=(
        "Vara is a weak-signal scanner for AI agents. It searches public "
        "sources across topic areas called planes (social, scientific, tech, "
        "economic, geopolitical, adjacent_possible, dark, persons) for early, "
        "low-volume signals — papers, posts, releases, and reports that may "
        "matter before they are widely noticed. Every signal comes with "
        "provenance: its source, when it was retrieved, and a novelty score.\n\n"
        "How to use it: call vara_run_scan with keywords (optionally "
        "target_entities, specific planes, or a wider sweep_depth_hours) to "
        "run a live scan; it returns a report with a scan_id. Follow up with "
        "vara_get_scan to re-read a report, vara_query_signals to search "
        "signals across scans, and vara_generate_fir to turn a scan into a "
        "readable Field Intel Report. Signals too weak to pass when first "
        "seen are not thrown away — they are held in the Veil, a watch list "
        "tracked over time; vara_get_veil_state shows what is being held. "
        "Held signals are unverified by definition. The Veil is evidence-only "
        "(operator ruling 2026-12-12): recurrence is a trigger for review, "
        "never a promotion — vara_veil_review_queue lists signals due for a "
        "governed decision with their full history, and vara_veil_decide "
        "promotes only by an explicit, recorded decision naming a reviewer "
        "and a reason. No Vault commit is executed by this server.\n\n"
        "Practical notes: vara_run_scan performs live network work and can "
        "take a while; all other tools are fast reads. Scan history is kept "
        "in the configured durable archive when storage is enabled, with an "
        "instance-local hot cache; without durable storage it may not survive "
        "instance recycling. Keep the scan_id and any report you need. No "
        "account or API key is required: anonymous scans run in a capped "
        "demo tier (24h sweep, up to 5 planes, a shared daily budget), and "
        "an operator-issued API key (Authorization: Bearer, or "
        "X-Vara-Api-Key) unlocks full-depth scans. Read tools are never "
        "budget-limited."
    ),
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
    transport_security=_TRANSPORT_SECURITY,
)


def _call(name: str, arguments: dict[str, Any]) -> Any:
    return call_tool(name, arguments)


@mcp.tool(
    title="Run Vara scan",
    description=(
        "Run a live scan of public sources for weak signals on a topic. "
        "Searches the selected planes (source categories) over the last "
        "sweep_depth_hours for the given keywords and target entities, scores "
        "what it finds for novelty, and returns a scan report whose signals "
        "each carry their source and retrieval time, plus a scan_id for "
        "follow-up calls. The only tool that changes state; it makes live "
        "network requests and can take a while. Scans are budget-tiered: "
        "anonymous callers are capped at a 24h sweep and 5 planes with a "
        "shared daily budget; an operator-issued API key unlocks full depth."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
)
def vara_run_scan(
    keywords: Annotated[list[str], Field(max_length=100, description="Search keywords for the scan.")] | None = None,
    active_planes: Annotated[
        list[
            Literal[
                "social",
                "scientific",
                "tech",
                "adjacent_possible",
                "economic",
                "dark",
                "geopolitical",
                "persons",
                "firecrawl",
            ]
        ]
        | None,
        Field(description="Planes (source categories) to search; omit to use the default set."),
    ] = None,
    sweep_depth_hours: Annotated[int, Field(ge=1, le=720, description="How far back to search, in hours (1-720).")] = 24,
    scan_label: Annotated[str, Field(max_length=200, description="Short label for this scan, shown in scan listings.")] | None = None,
    enable_dual_track: Annotated[bool, Field(description="Track weak and strong signals on separate tracks.")] = True,
    high_novelty_floor: Annotated[float, Field(ge=0.0, le=1.0, description="Novelty score at or above which a signal passes as strong.")] = 0.15,
    weak_novelty_floor: Annotated[float, Field(ge=0.0, le=1.0, description="Novelty score at or above which a signal is held in the Veil instead of discarded.")] = 0.05,
    enable_multi_timescale: Annotated[bool, Field(description="Re-check signals across multiple timescales.")] = True,
    use_firecrawl: Annotated[bool, Field(description="Use Firecrawl to fetch pages that need rendering.")] = False,
    enable_priority_harvesters: Annotated[bool, Field(description="Run the wired priority-API enrichment harvesters (arXiv + GitHub agent topics).")] = True,
    enable_differential_harvest: Annotated[bool, Field(description="Run the wired differential lab-page watch enrichment.")] = True,
    veil_advance: Annotated[bool, Field(description="Advance Veil state (missed-scan TTL, holds, expiries) from this scan. Default False (fail closed): only FIR-cycle scans set this True, via the pinned client. Targeted, diagnostic, and ad-hoc scans must leave it False.")] = False,
    generate_fir: Annotated[bool, Field(description="Also generate a Field Intel Report from the scan.")] = False,
    extra_rss_feeds: Annotated[list[str], Field(max_length=50, description="Extra RSS feed URLs to include in the scan (SSRF-guarded).")] | None = None,
    extra_substacks: Annotated[list[str], Field(max_length=50, description="Extra Substack publications to include in the scan.")] | None = None,
    target_entities: Annotated[list[str], Field(max_length=50, description="Named entities (people, organisations, projects) to track in the scan.")] | None = None,
    identity: Annotated[dict[str, Any] | None, Field(description="Caller identity record, kept with the scan for lineage.")] = None,
    runtime_state: Annotated[dict[str, Any] | None, Field(description="Runtime state to record with the scan.")] = None,
    lineage: Annotated[list[dict[str, Any]] | None, Field(description="Prior lineage records to attach to the scan.")] = None,
) -> Any:
    arguments = {
        "keywords": keywords,
        "target_entities": target_entities,
        "identity": identity,
        "runtime_state": runtime_state,
        "lineage": lineage,
        "active_planes": active_planes,
        "sweep_depth_hours": sweep_depth_hours,
        "scan_label": scan_label,
        "enable_dual_track": enable_dual_track,
        "high_novelty_floor": high_novelty_floor,
        "weak_novelty_floor": weak_novelty_floor,
        "enable_multi_timescale": enable_multi_timescale,
        "use_firecrawl": use_firecrawl,
        "enable_priority_harvesters": enable_priority_harvesters,
        "enable_differential_harvest": enable_differential_harvest,
        "veil_advance": veil_advance,
        "generate_fir": generate_fir,
        # Caller-supplied feeds: SSRF-guarded at the tool boundary and at
        # the vendor fetch site (private/link-local destinations rejected,
        # optional VARA_FEED_HOST_ALLOWLIST enforced). See src/ssrf_guard.py.
        "extra_rss_feeds": extra_rss_feeds,
        "extra_substacks": extra_substacks,
    }
    return _call("vara_run_scan", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="List Vara scans",
    description=(
        "List previous scans, newest first (metadata only). History is "
        "read from the configured durable archive when available, with a "
        "local hot cache; without durable storage, older scans may be lost "
        "when the server instance is recycled."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_list_scans(
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum number of scans to list.")] = 20,
    since: Annotated[str | None, Field(description="Only scans from this date and time onward (ISO 8601).")] = None,
    label_contains: Annotated[str | None, Field(description="Only scans whose label contains this text.")] = None,
) -> Any:
    arguments = {"limit": limit, "since": since, "label_contains": label_contains}
    return _call("vara_list_scans", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Get Vara scan",
    description=(
        "Get the complete report of a previous scan by its scan_id (a unique "
        "prefix works too), including the signals it found."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_get_scan(
    scan_id: Annotated[str, Field(description="Scan ID to retrieve; a unique prefix works too.")],
    include_signals: Annotated[bool, Field(description="Include the signal bodies in the report.")] = True,
) -> Any:
    return _call(
        "vara_get_scan",
        {"scan_id": scan_id, "include_signals": include_signals},
    )


@mcp.tool(
    title="Query Vara signals",
    description=(
        "Search the signals collected by past scans. Filter by plane (source "
        "category), minimum novelty score, entity, or date range. Set "
        "include_veil_hold to also search signals that were held back as too "
        "weak (see vara_get_veil_state)."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_query_signals(
    plane: Annotated[str | None, Field(description="Only signals from this plane (source category).")] = None,
    min_novelty: Annotated[float, Field(ge=0.0, le=1.0, description="Minimum novelty score a signal must have.")] | None = None,
    entity: Annotated[str | None, Field(description="Only signals mentioning this entity.")] = None,
    since: Annotated[str | None, Field(description="Only signals retrieved from this date and time onward (ISO 8601).")] = None,
    until: Annotated[str | None, Field(description="Only signals retrieved up to this date and time (ISO 8601).")] = None,
    origin: Annotated[Literal["passed", "veil_promoted", "any"], Field(description="Only signals with this origin: passed the gate, promoted from the Veil, or any.")] = "any",
    canonized_only: Annotated[bool, Field(description="Only signals bound into the canonical vault.")] = False,
    include_veil_hold: Annotated[bool, Field(description="Also include signals currently held in the Veil.")] = False,
    limit: Annotated[int, Field(ge=1, le=200, description="Maximum number of signals to return.")] = 50,
) -> Any:
    arguments = {
        "plane": plane,
        "min_novelty": min_novelty,
        "entity": entity,
        "since": since,
        "until": until,
        "origin": origin,
        "canonized_only": canonized_only,
        "include_veil_hold": include_veil_hold,
        "limit": limit,
    }
    return _call("vara_query_signals", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Get Veil state",
    description=(
        "Show the Veil: signals Vara judged too weak to pass when first seen, "
        "kept on a watch list and re-checked over time. Trajectories show "
        "whether a held signal is strengthening or fading. Held signals are "
        "unverified — being in the Veil is not a result."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_get_veil_state(
    plane: Annotated[str | None, Field(description="Only held signals from this plane (source category).")] = None,
    signal_id: Annotated[str | None, Field(description="One held signal to show, by signal ID.")] = None,
    include_trajectories: Annotated[bool, Field(description="Include each held signal's strengthening-or-fading trajectory.")] = True,
) -> Any:
    arguments = {
        "plane": plane,
        "signal_id": signal_id,
        "include_trajectories": include_trajectories,
    }
    return _call("vara_get_veil_state", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Veil review queue",
    description=(
        "List held Veil signals due for a governed decision, with their "
        "full observation history — signals that recurred at the review "
        "threshold, plus records promoted under the retired auto-promote "
        "rule and awaiting disposition. Evidence-only Veil (operator "
        "ruling 2026-12-12): recurrence is a trigger for review, never "
        "a promotion. A signal must be reviewable here before it can be "
        "promoted, and promotion happens only via vara_veil_decide."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_veil_review_queue(
    plane: Annotated[str | None, Field(description="Only review-due signals from this plane (source category).")] = None,
    signal_id: Annotated[str | None, Field(description="One review-due signal to show, by signal ID.")] = None,
) -> Any:
    arguments = {"plane": plane, "signal_id": signal_id}
    return _call("vara_veil_review_queue", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Decide a Veil promotion",
    description=(
        "Execute one explicit governed Veil transition: promote, demote, "
        "or expire a signal from the Veil review queue. Requires a named "
        "reviewer, a reason, and confirm=True. Promotion moves the signal "
        "to a governed-promoted tombstone and records the decision "
        "(reviewer, reason, commit decision) in the decision ledger; it "
        "never writes to any Vault. commit_decision 'vault_commit_requested' "
        "records a handoff request for the canonical Vault pipeline only."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
)
def vara_veil_decide(
    signal_id: Annotated[str, Field(description="Signal ID from the Veil review queue.")],
    decision: Annotated[Literal["promote", "demote", "expire"], Field(description="Governed transition to execute.")],
    reviewer: Annotated[str, Field(description="Named reviewer / authority making this decision (required).")],
    reason: Annotated[str, Field(description="Why this decision is being made (required).")],
    commit_decision: Annotated[Literal["no_commit", "vault_commit_requested"], Field(description="Vault-commit choice for a promotion: explicit no-commit, or a handoff request to the canonical Vault pipeline (never executed here).")] = "no_commit",
    review_by: Annotated[str | None, Field(description="Who reviews the Vault handoff, when commit_decision is vault_commit_requested (required then).")] = None,
    resume_condition: Annotated[str | None, Field(description="Condition under which this decision should be re-evaluated.")] = None,
    confirm: Annotated[bool, Field(description="Must be True: a governed Veil transition must be an explicit, confirmed act.")] = False,
) -> Any:
    arguments = {
        "signal_id": signal_id,
        "decision": decision,
        "reviewer": reviewer,
        "reason": reason,
        "commit_decision": commit_decision,
        "review_by": review_by,
        "resume_condition": resume_condition,
        "confirm": confirm,
    }
    return _call("vara_veil_decide", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Compact Veil tombstones",
    description=(
        "Remove terminal Veil tombstones that already have a recorded "
        "disposition decision. Dry-run by default (lists what would be "
        "removed). Removal requires confirm=True, a named reviewer, and "
        "a reason; removed entries are archived first, so compaction is "
        "reversible. Tombstones without a disposition decision are never "
        "removed."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
)
def vara_veil_compact(
    reviewer: Annotated[str, Field(description="Named reviewer authorizing the compaction (required).")],
    reason: Annotated[str, Field(description="Why these tombstones are being compacted (required).")],
    confirm: Annotated[bool, Field(description="Must be True to actually remove anything; False (default) is a dry run.")] = False,
) -> Any:
    arguments = {"reviewer": reviewer, "reason": reason, "confirm": confirm}
    return _call("vara_veil_compact", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Restore Veil diagnostic expiries",
    description=(
        "Governed Veil #1 repair (2026-12-18): re-hold EXPIRED tombstones "
        "killed by diagnostic scans and purge diagnostic-origin holds. "
        "Dry-run by default (writes nothing, returns the exact "
        "would-restore / would-purge sets with recomputed counters, "
        "enumerated server-side from the tombstones). Execute mode "
        "requires a named reviewer and reason, fails closed on any "
        "mismatch with live tombstones, and writes the decision record "
        "to the ledger before state. The 183 legacy PROMOTED tombstones "
        "are never touched, and the 412 entries expired by the Dec 13 "
        "targeted scans (rule working as designed) are never restored. "
        "TTL stays 3; this never promotes anything."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=False,
    ),
)
def vara_veil_restore(
    reviewer: Annotated[str, Field(description="Named reviewer / authority making this decision (required).")],
    reason: Annotated[str, Field(description="Why this restore is being made (required).")],
    diagnostic_scan_ids: Annotated[list[str], Field(description="The diagnostic scan ids whose misses expired the tombstones to restore (e.g. the three Dec 18 diagnostic scans).")],
    dry_run: Annotated[bool, Field(description="True (default) lists what would be restored/purged and writes nothing; False executes the restore.")] = True,
    signal_ids: Annotated[list[str] | None, Field(description="Optional explicit signal ids to restore; execute mode aborts if any is not a matching restore candidate.")] = None,
) -> Any:
    arguments = {
        "reviewer": reviewer,
        "reason": reason,
        "diagnostic_scan_ids": diagnostic_scan_ids,
        "dry_run": dry_run,
        "signal_ids": signal_ids,
    }
    return _call("vara_veil_restore", {k: v for k, v in arguments.items() if v is not None})


@mcp.tool(
    title="Generate FIR",
    description=(
        "Turn a scan into a Field Intel Report: a readable intelligence "
        "brief built from the scan's signals, with provenance attached. "
        "format 'operator_tier' is the full report (keyed callers); "
        "'free' is the FFIR — a Free Field Intel Report, observed signals "
        "only, which is what anonymous callers receive; 'lightweight' is "
        "a short brief."
    ),
    annotations=ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
)
def vara_generate_fir(
    scan_id: Annotated[str, Field(description="Scan ID to turn into a report.")],
    series: Annotated[str | None, Field(description="Report series name (for example FIR-029).")] = None,
    baseline: Annotated[str | None, Field(description="Baseline scan or report to compare against.")] = None,
    format: Annotated[Literal["operator_tier", "lightweight", "free"], Field(description="Report format: full operator-tier report, short lightweight brief, or free observed-signals-only report.")] = "operator_tier",
    next_cycle_hint: Annotated[str | None, Field(description="Hint for what the next scan cycle should watch.")] = None,
) -> Any:
    arguments = {
        "scan_id": scan_id,
        "series": series,
        "baseline": baseline,
        "format": format,
        "next_cycle_hint": next_cycle_hint,
    }
    return _call("vara_generate_fir", {k: v for k, v in arguments.items() if v is not None})


# ─── Resources (MCP upgrade Phase 1, 2026-10-07) ─────────────────────────────
# Until now this server advertised `resources` capability but exposed zero
# resources: every read was a tool call returning an unbounded blob (a full
# scan report = manifest + every signal body in one response). Resources make
# scans addressable at signal granularity — the URI is the provenance:
#
#   vara://scans                            index of archived scans (manifests)
#   vara://scan/{scan_id}                   one scan: metadata + signal INDEX
#                                           (bodies are NOT inlined)
#   vara://scan/{scan_id}/signal/{signal_id}  one signal, full body
#   vara://scan/{scan_id}/lineage           provenance view of a scan, with
#                                           lineage gaps stated as nulls
#   vara://veil/state                       current Veil hold
#
# All handlers reuse the same data functions as the tools (src/tools.py), so
# resource reads and tool reads cannot diverge.

import json as _json


def _signal_address(sig: dict, position: int) -> str:
    """Addressable identity for a signal within its scan.

    Modern signals carry signal_id/source_id. Legacy scans (e.g. the Sep 2
    seed) carry neither — those signals are addressed positionally as
    "idx:{n}" so every signal in every scan stays reachable as a resource.
    """
    return sig.get("signal_id") or sig.get("source_id") or f"idx:{position}"


def _signal_index_entry(scan_id: str, sig: dict, position: int = 0) -> dict:
    sid = sig.get("signal_id") or sig.get("source_id")
    return {
        "signal_id": sid,
        "source_id": sig.get("source_id"),
        "plane": sig.get("plane"),
        "title": sig.get("title"),
        "url": sig.get("url"),
        "novelty_score": sig.get("novelty_score"),
        "track": sig.get("track"),
        "uri": f"vara://scan/{scan_id}/signal/{_signal_address(sig, position)}",
    }


@mcp.resource(
    "vara://scans",
    name="vara-scans",
    description="Index of archived Vara scans (metadata only, newest first).",
    mime_type="application/json",
)
def scans_resource() -> str:
    return _json.dumps(_tools_data.vara_list_scans({"limit": 50}), default=str)


@mcp.resource(
    "vara://scan/{scan_id}",
    name="vara-scan",
    description=(
        "One Vara scan report with its signals replaced by an index of "
        "per-signal resource URIs. Read vara://scan/{id}/signal/{signal_id} "
        "for a signal body."
    ),
    mime_type="application/json",
)
def scan_resource(scan_id: str) -> str:
    # NOTE: scan reports carry a top-level "error" field that is null on
    # success — failure is a non-empty error string, never key presence.
    data = _tools_data.vara_get_scan({"scan_id": scan_id, "include_signals": True})
    if data.get("error"):
        return _json.dumps({"error": data["error"]}, default=str)
    signals = data.get("signals") or []
    out = {k: v for k, v in data.items() if k != "signals"}
    out["signal_count"] = len(signals)
    out["signals_index"] = [
        _signal_index_entry(str(data.get("scan_id") or scan_id), s, i)
        for i, s in enumerate(signals)
    ]
    out["lineage_uri"] = f"vara://scan/{data.get('scan_id') or scan_id}/lineage"
    return _json.dumps(out, default=str)


@mcp.resource(
    "vara://scan/{scan_id}/signal/{signal_id}",
    name="vara-scan-signal",
    description="One signal from a Vara scan, full body, with its scan provenance.",
    mime_type="application/json",
)
def scan_signal_resource(scan_id: str, signal_id: str) -> str:
    data = _tools_data.vara_get_scan({"scan_id": scan_id, "include_signals": True})
    if data.get("error"):
        return _json.dumps({"error": data["error"]}, default=str)
    signals = data.get("signals") or []
    if signal_id.startswith("idx:"):
        try:
            pos = int(signal_id[4:])
        except ValueError:
            pos = -1
        if 0 <= pos < len(signals):
            return _json.dumps(
                {
                    "scan_id": data.get("scan_id"),
                    "scan_timestamp": data.get("timestamp"),
                    "config_hash": data.get("config_hash"),
                    "identity": "positional — this signal carries no signal_id/source_id (legacy scan)",
                    "signal": signals[pos],
                },
                default=str,
            )
        return _json.dumps(
            {"error": f"No signal at position {signal_id} in scan '{data.get('scan_id') or scan_id}'"},
            default=str,
        )
    for sig in signals:
        if signal_id in (sig.get("signal_id"), sig.get("source_id")):
            return _json.dumps(
                {
                    "scan_id": data.get("scan_id"),
                    "scan_timestamp": data.get("timestamp"),
                    "config_hash": data.get("config_hash"),
                    "signal": sig,
                },
                default=str,
            )
    return _json.dumps(
        {"error": f"No signal '{signal_id}' in scan '{data.get('scan_id') or scan_id}'"},
        default=str,
    )


@mcp.resource(
    "vara://scan/{scan_id}/lineage",
    name="vara-scan-lineage",
    description=(
        "Provenance view of a scan: scan-level provenance plus per-signal "
        "source fields. Fields the scan pipeline does not record are "
        "returned as explicit nulls and named in lineage_gaps — never filled."
    ),
    mime_type="application/json",
)
def scan_lineage_resource(scan_id: str) -> str:
    data = _tools_data.vara_get_scan({"scan_id": scan_id, "include_signals": True})
    if data.get("error"):
        return _json.dumps({"error": data["error"]}, default=str)
    signals = data.get("signals") or []
    gaps = []
    if signals and all("retrieved_at" not in s for s in signals):
        gaps.append("per-signal retrieved_at is not recorded by the scan pipeline")
    if signals and all("disposition" not in s for s in signals):
        gaps.append("per-signal disposition is not recorded in scan reports")
    if signals and all("content_hash" not in s for s in signals):
        gaps.append("per-signal content_hash is not recorded in scan reports")
    return _json.dumps(
        {
            "scan_id": data.get("scan_id"),
            "scan_label": data.get("scan_label"),
            "retrieved_at": data.get("timestamp"),
            "config_hash": data.get("config_hash"),
            "keywords": data.get("keywords"),
            "active_planes": data.get("active_planes"),
            "canonical_conformance": data.get("canonical_conformance"),
            "signal_lineage": data.get("signal_lineage"),
            "all_signals": data.get("all_signals"),
            "signals": [
                {
                    "signal_id": s.get("signal_id") or s.get("source_id"),
                    "source_id": s.get("source_id"),
                    "source": s.get("source") or s.get("source_id"),
                    "url": s.get("url"),
                    "feed_tier": s.get("feed_tier"),
                    "entity_first_seen": s.get("entity_first_seen"),
                    "track": s.get("track"),
                    "retrieved_at": s.get("retrieved_at"),
                    "disposition": s.get("disposition"),
                    "content_hash": s.get("content_hash"),
                    "uri": f"vara://scan/{data.get('scan_id')}/signal/{_signal_address(s, i)}",
                }
                for i, s in enumerate(signals)
            ],
            "lineage_gaps": gaps,
        },
        default=str,
    )


@mcp.resource(
    "vara://veil/state",
    name="vara-veil-state",
    description=(
        "The Veil watch list: signals held back as too weak when first seen, "
        "with their trajectories over time. See the vara_get_veil_state tool."
    ),
    mime_type="application/json",
)
def veil_state_resource() -> str:
    return _json.dumps(_tools_data.vara_get_veil_state({}), default=str)



async def owners(request: Request):
    """VerifyMCP ownership document, served at /.well-known/owners.json.

    Per https://verifymcp.io/docs/build/owners-json — lists the account
    addresses that own the servers on this host. Served as-is (plain JSON,
    no auth) because a claim rests on evidence anyone can check.
    """
    return {
        "$schema": "https://verifymcp.io/schemas/owners.json",
        "owners": [
            "kushkillerjsixx66@gmail.com",
            "lattice.liminaljermo@gmail.com",
        ],
    }


async def health(request: Request):
    """Return a lightweight health document from the parent FastAPI app."""
    from . import durable as _durable
    from . import ssrf_guard as _ssrf

    return {
        "status": "ok",
        "service": "vara-mcp",
        "mcp_base": "/api/mcp",
        "durable": {"backend": _durable.backend_name(), "enabled": _durable.enabled()},
        "ssrf_guard": {"module": "src.ssrf_guard", "feed_allowlist_configured": bool(_ssrf.feed_host_allowlist())},
        "tools": [
            "vara_run_scan",
            "vara_list_scans",
            "vara_get_scan",
            "vara_query_signals",
            "vara_get_veil_state",
            "vara_veil_review_queue",
            "vara_veil_decide",
            "vara_veil_compact",
            "vara_veil_restore",
            "vara_generate_fir",
        ],
        "resources": [
            "vara://scans",
            "vara://scan/{scan_id}",
            "vara://scan/{scan_id}/signal/{signal_id}",
            "vara://scan/{scan_id}/lineage",
            "vara://veil/state",
        ],
    }


mcp_http_app = mcp.streamable_http_app()


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    async with contextlib.AsyncExitStack() as stack:
        await stack.enter_async_context(mcp.session_manager.run())
        yield


class _NormalizeMcpPath:
    """Rewrite /api/mcp → /api/mcp/ internally so the mounted app matches.

    No client-visible redirect; the original POST body is preserved.

    CPU-burn guard (2026-10-29): this server is stateless (stateless_http,
    json_response) and has no server-initiated messages to stream, but the
    SDK's GET handler still opens an SSE stream that never closes — on
    Vercel each such GET ran to the 300s function cap and burned Fluid
    Active CPU (directory crawlers probing the endpoint made it a daily
    bleed). The MCP spec permits a server that offers no standalone SSE
    stream to answer GET with 405; do exactly that, immediately, and the
    same for DELETE (no sessions exist to terminate). POST is untouched.
    """

    _BLOCKED_METHODS = ("GET", "DELETE")
    _BLOCKED_BODY = (
        b'{"jsonrpc":"2.0","error":{"code":-32000,"message":'
        b'"Method Not Allowed: stateless MCP server, POST only"},"id":null}'
    )

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method") == "POST" \
                and scope.get("path") in ("/api/mcp", "/api/mcp/"):
            # Park the caller's API key + client IP in contextvars for the
            # scan-budget gate (src/budget.py). Values are used only for
            # tier resolution and hashed counting — never logged or echoed.
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in scope.get("headers") or []
            }
            api_key = headers.get("x-vara-api-key")
            auth = headers.get("authorization") or ""
            if not api_key and auth.lower().startswith("bearer "):
                api_key = auth[7:].strip()
            forwarded = headers.get("x-forwarded-for") or ""
            caller_ip = forwarded.split(",")[0].strip() or None
            if caller_ip is None and scope.get("client"):
                caller_ip = scope["client"][0]
            request_context.set_caller(api_key, caller_ip)
        if scope["type"] == "http" and scope.get("path") in ("/api/mcp", "/api/mcp/"):
            if scope.get("method") in self._BLOCKED_METHODS:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 405,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"allow", b"POST"),
                            (
                                b"content-length",
                                str(len(self._BLOCKED_BODY)).encode(),
                            ),
                        ],
                    }
                )
                await send(
                    {"type": "http.response.body", "body": self._BLOCKED_BODY}
                )
                return
            if scope.get("path") == "/api/mcp":
                scope = dict(scope)
                scope["path"] = "/api/mcp/"
                if "raw_path" in scope:
                    scope["raw_path"] = b"/api/mcp/"
        await self.app(scope, receive, send)


app = FastAPI(
    title="Vara MCP Server",
    description=(
        "Vara scans the outside world across five planes — technology, "
        "science, the adjacent possible, economics, and geopolitics — and "
        "returns a structured report of what changed, giving companies and "
        "buyers an early-warning tool for their arsenal: they see it before "
        "it reaches them."
    ),
    version="1.0.0",
    lifespan=lifespan,
    redirect_slashes=False,
    docs_url=None,
    redoc_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)

# The module-level `app` is rebound to the _NormalizeMcpPath ASGI wrapper at
# the bottom of this file, so the docs handlers must not read FastAPI
# attributes off the module global: at request time it is the wrapper, which
# has no `openapi_url` / `title` / `swagger_ui_oauth2_redirect_url`, and
# every GET /docs and GET /redoc raised AttributeError (500 since PR #42).
# Keep a direct reference to the FastAPI app for the handlers below.
_fastapi_app = app

# Custom documentation endpoints with Vercel Web Analytics integration
@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html():
    """Swagger UI with Vercel Web Analytics."""
    html = get_swagger_ui_html(
        openapi_url=_fastapi_app.openapi_url,
        title=_fastapi_app.title + " - Swagger UI",
        oauth2_redirect_url=_fastapi_app.swagger_ui_oauth2_redirect_url,
        swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js",
        swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css",
    )
    # Inject Vercel Web Analytics script
    analytics_script = '<script defer src="/_vercel/insights/script.js"></script>'
    html_with_analytics = html.body.decode('utf-8').replace('</head>', f'{analytics_script}</head>')
    return HTMLResponse(content=html_with_analytics)


@app.get("/redoc", include_in_schema=False)
async def redoc_html():
    """ReDoc documentation with Vercel Web Analytics."""
    html = get_redoc_html(
        openapi_url=_fastapi_app.openapi_url,
        title=_fastapi_app.title + " - ReDoc",
        redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@next/bundles/redoc.standalone.js",
    )
    # Inject Vercel Web Analytics script
    analytics_script = '<script defer src="/_vercel/insights/script.js"></script>'
    html_with_analytics = html.body.decode('utf-8').replace('</head>', f'{analytics_script}</head>')
    return HTMLResponse(content=html_with_analytics)


# Health belongs to the parent app, not the mounted MCP sub-application.
# This keeps the documented probe stable at /health, outside /api/mcp/.
app.add_api_route("/health", health, methods=["GET"], include_in_schema=False)
app.add_api_route("/.well-known/owners.json", owners, methods=["GET"], include_in_schema=False)

# Mount at the slash form that the Streamable HTTP app matches as path "/".
app.mount("/api/mcp/", mcp_http_app)

# Outermost ASGI wrapper: present exact /api/mcp as /api/mcp/ to the router.
app = _NormalizeMcpPath(app)  # type: ignore[assignment]


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT)


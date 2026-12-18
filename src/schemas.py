"""JSON Schema definitions for Vara MCP tools."""
from __future__ import annotations

TOOLS = [
    {
        "name": "vara_run_scan",
        "description": "Execute a full Real Vara scan using the operational dual-track, multi-timescale pipeline. Returns a VaraScanReport plus canonical conformance and, when eligible, a non-executing handoff request for the canonical Vault pipeline.",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "keywords": {"type": "array", "items": {"type": "string"}},
                "target_entities": {"type": "array", "items": {"type": "string"}, "description": "True entity targeting: when set, only signals whose title/content name at least one listed entity (word-boundary match) proceed to routing/clustering; dropped signals are counted in the report's entity_filter stats. Each entity also contributes harvest domains automatically (a Google News query feed plus any verified official newsroom feed), and entity names join the harvest keywords."},
                "active_planes": {"type": "array", "items": {"type": "string", "enum": ["social", "scientific", "tech", "adjacent_possible", "economic", "dark", "geopolitical", "persons", "firecrawl"]}},
                "sweep_depth_hours": {"type": "integer", "minimum": 1, "maximum": 720, "default": 24},
                "scan_label": {"type": "string"},
                "enable_dual_track": {"type": "boolean", "default": True},
                "high_novelty_floor": {"type": "number", "default": 0.15},
                "weak_novelty_floor": {"type": "number", "default": 0.05},
                "enable_multi_timescale": {"type": "boolean", "default": True},
                "use_firecrawl": {"type": "boolean", "default": False},
                "enable_priority_harvesters": {"type": "boolean", "default": True, "description": "Run the wired priority-API enrichment harvesters (arXiv + GitHub agent topics) after plane intake. Failure-isolated per source; a source failure never fails the scan."},
                "enable_differential_harvest": {"type": "boolean", "default": True, "description": "Run the wired differential lab-page watch enrichment (OpenAI blog, Anthropic news, DeepMind blog, Meta AI blog). State is routed through the durable data root; without a durable backend it is instance-local."},
                "veil_advance": {"type": "boolean", "default": False, "description": "Advance Veil state from this scan. Default False (fail closed): only FIR-cycle scans set this True. Targeted, diagnostic, and ad-hoc scans must leave it False, or their misses advance TTL and expire holds."},
                "generate_fir": {"type": "boolean", "default": False},
                "extra_rss_feeds": {"type": "array", "items": {"type": "string"}, "description": "Caller-supplied RSS/Atom feed URLs. SSRF-guarded: public http(s) only, private/link-local/loopback destinations rejected at validation and at connect time, redirect hops re-validated, optional VARA_FEED_HOST_ALLOWLIST enforced."},
                "extra_substacks": {"type": "array", "items": {"type": "string"}, "description": "Caller-supplied Substack base URLs (the /feed path is appended). Same SSRF guard as extra_rss_feeds."},
                "identity": {
                    "type": "object",
                    "description": "Optional caller-supplied operator identity for canonical Veil boundary validation. Identity does not create authority or lineage.",
                    "properties": {
                        "operator_id": {"type": "string"},
                        "role": {"type": "string"},
                        "sovereignty": {"type": "string"},
                    },
                },
                "runtime_state": {
                    "type": "object",
                    "description": "Optional caller-supplied runtime state for canonical Veil boundary validation. Runtime state does not create authority or lineage.",
                    "properties": {
                        "altitude": {"type": "string"},
                        "state": {"type": "string"},
                    },
                },
                "canonical_promotion": {"type": "string", "description": "Canonical promotion is eligibility only. The public MCP never executes or commits Vault promotion; eligible results carry a governed handoff payload for the canonical Vault pipeline."},
                "lineage": {
                    "type": "array",
                    "description": "Caller-supplied canonical Vara lineage entries. Required for canonical status and promotion; MCP never derives authoritative lineage.",
                    "items": {
                        "type": "object",
                        "required": ["seq", "operator_id", "role", "altitude"],
                        "properties": {
                            "seq": {},
                            "operator_id": {"type": "string"},
                            "role": {"type": "string"},
                            "altitude": {"type": "string"}
                        }
                    }
                },
            },
            "required": [],
        },
    },
    {
        "name": "vara_list_scans",
        "description": "List historical Vara scan metadata from the local archive.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                "since": {"type": "string"},
                "label_contains": {"type": "string"},
            },
        },
    },
    {
        "name": "vara_get_scan",
        "description": "Retrieve a complete historical VaraScanReport by scan_id (or short prefix).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
                "include_signals": {"type": "boolean", "default": True},
            },
            "required": ["scan_id"],
        },
    },
    {
        "name": "vara_query_signals",
        "description": "Query the committed Vault corpus (and optionally current Veil hold).",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "plane": {"type": "string"},
                "min_novelty": {"type": "number", "minimum": 0, "maximum": 1},
                "entity": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "origin": {"type": "string", "enum": ["passed", "veil_promoted", "any"], "default": "any"},
                "canonized_only": {"type": "boolean", "default": False},
                "include_veil_hold": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
            },
        },
    },
    {
        "name": "vara_get_veil_state",
        "description": "Inspect current Veil hold entries and trajectories.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "plane": {"type": "string"},
                "signal_id": {"type": "string"},
                "include_trajectories": {"type": "boolean", "default": True},
            },
        },
    },
    {
        "name": "vara_generate_fir",
        "description": "Generate an Operator-Tier or lightweight Field Intel Report from a scan_id.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_id": {"type": "string"},
                "series": {"type": "string"},
                "baseline": {"type": "string"},
                "format": {"type": "string", "enum": ["operator_tier", "lightweight"], "default": "operator_tier"},
                "next_cycle_hint": {"type": "string"},
            },
            "required": ["scan_id"],
        },
    },
]

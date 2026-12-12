# Vara MCP — Architecture Notes

## Source of truth

- **Runtime implementation**: local dual-track derivative (vendored under `vendor/vara/`).
- **Contracts & naming**: main branch of canonical-vault.
- **Veil rule (operator ruling 2026-12-12, transition-veil-promotion-d25)**: evidence-only. Recurrence is evidence, never authority — a held signal reaching the review threshold becomes due for a governed decision, never promoted automatically. Promotion happens only via `vara_veil_decide`, by an explicit recorded decision (reviewer, reason, commit decision). No Vault commit is executed by this server.
- **Governance stage (Dec 8 adapter / Dec 10 runtime stage)**: annotation-only. Both run after scan output is fixed; they do not gate, veto, or re-decide Veil or Sentinel dispositions. The report stamps this as `canonical_conformance.governance_stage: annotation_only`.

## Tools

| Tool | Primary capability |
|------|--------------------|
| `vara_run_scan` | Live dual-track scan → VaraScanReport (+ optional FIR) |
| `vara_list_scans` | Inventory of `vara_output/scan_*.json` |
| `vara_get_scan` | Full historical report by id/prefix |
| `vara_query_signals` | Filtered read of `vault_signals.json` (+ optional Veil hold) |
| `vara_get_veil_state` | Current hold + trajectories (labels seeded vs live state) |
| `vara_veil_review_queue` | Held signals due for a governed decision, with full history |
| `vara_veil_decide` | Explicit governed Veil transition: promote / demote / expire |
| `vara_veil_compact` | Remove dispositioned terminal tombstones (dry-run by default) |
| `vara_generate_fir` | Operator-Tier markdown from a scan |

## Data paths (configurable)

```
VARA_PACKAGE_PATH  → directory containing vara_scan.py, harvesters, etc.
VARA_DATA_ROOT     → directory containing vault_signals.json, veil_hold.json, vara_output/
```

Defaults point at `vendor/vara` so historical signals remain accessible.

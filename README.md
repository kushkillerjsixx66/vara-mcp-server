# Vara MCP Server

<a href="https://lounge.ai/@liminaljermo"><img src="https://lounge.ai/api/badge/liminaljermo" alt="Jeremy Sebastian on Lounge" height="28"></a>

Vara is a **weak-signal scanner** that any MCP-compatible AI client can call. It searches public sources — papers, posts, releases, feeds — for early, low-volume signals on topics you choose, scores them for novelty, and returns every signal with its provenance: where it came from, when it was retrieved, and how it was judged. Signals too weak to trust yet are not discarded; they are held in a watch list (the Veil) and re-checked as they develop. Vara can also turn a scan into a **Field Intel Report**: a readable brief with its evidence attached.

## Status

**v1.0.0 — production** (designated 2026-11-30). The full loop — scan, tiered scan budget, durable archive, the Veil watch list, Field Intel Reports — is verified end to end against the live deployment, including durable-write convergence across server instances.

Known limits of the v1 line:

- Key fulfilment is manual: a purchased key is issued by the operator, not provisioned automatically.
- Scan-budget counters are approximate across server instances (a budget, not a hard quota).
- Durable storage runs in its public-store configuration in v1 (unguessable paths); a private-store configuration with compare-and-swap writes is supported and planned.
- Veil promotion (a held signal strengthening across scans) is implemented and unit-tested; the first live promotion is still to come.

## Use it

Vara is hosted — there is nothing to install, and no account or API key is needed to start. Point any MCP client at:

```
https://vara-mcp-server.vercel.app/api/mcp
```

Claude Code:

```
claude mcp add --transport http vara-mcp-server https://vara-mcp-server.vercel.app/api/mcp
```

The working flow:

1. **Scan** — `vara_run_scan` with keywords for your topic (optionally `target_entities`, specific `active_planes`, or a wider `sweep_depth_hours`). It searches live sources and returns a report with a `scan_id`.

Optional Firecrawl acquisition can be enabled with `use_firecrawl: true` or by including `firecrawl` in `active_planes`. Set `FIRECRAWL_API_KEY` on the server. Firecrawl results retain the `firecrawl` acquisition plane and pass through the existing Vara pipeline; the adapter does not invent publication freshness. Provider failures are surfaced in the report's `acquisition` object rather than being reported as an observed-empty search. Firecrawl counts toward the scan tier's plane cap.

Every scan also runs two wired enrichment harvesters after plane intake (both on by default; `enable_priority_harvesters: false` / `enable_differential_harvest: false` opt out): priority APIs — arXiv (cs.AI / cs.LG / cs.CL / cs.CR) and GitHub agent/MCP topic search — and a differential watch over the OpenAI blog, Anthropic news, DeepMind blog, and Meta AI blog, which emits a signal only when a watched page changes. Each enrichment source is failure-isolated (a source failure is recorded in `acquisition.enrichment_errors` and never fails the scan), all fetches are SSRF-guarded, and GitHub unauthenticated rate limits return empty rather than retrying. Differential state lives on the configured data root and is persisted through the durable backend when one is configured; without one it is instance-local. The Federal Register source named in the priority harvesters' header has no implementation and is not wired; the dead `crypto_harvester.py` placeholder is not wired either.

Scan output eligibility is distinct from Vault commitment: `sentinel_passed` and `veil_promoted` describe pipeline outcomes, while `vault_committed` and `canonized` remain zero unless an authorized Vault integration performs those transitions.
2. **Read** — `vara_get_scan` re-reads a report; `vara_query_signals` searches the signals from past scans by category, novelty, entity, or date.
3. **Report** — `vara_generate_fir` turns a scan into a Field Intel Report.
4. **Watch** — signals too weak to pass are held in the Veil instead of discarded. `vara_get_veil_state` shows the watch list and whether held signals are strengthening or fading.

Two honest limits: a scan does live network work and can take a while (on this free-tier host it can occasionally time out — retrying is safe), and scan history is archived on the running instance, so older scans may not always be reachable. Keep the `scan_id` of anything you care about.

## Access tiers

- **Free** — no key. Scans are capped at a 24-hour sweep and up to 5 planes, with a shared daily budget (10/day, 5 per caller). Reports come back as an **FFIR** (Free Field Intel Report): the top observed signals, no interpretation layer. All read tools — listing scans, re-reading reports, querying signals, checking the Veil — are unlimited.
- **Full-Depth Key — $99/month** — an operator-issued API key unlocks the full instrument: 168-hour sweep, all planes, up to 5 scans per day, and full-format Field Intel Reports. [Get a Full-Depth Key](https://buy.stripe.com/eVqeVd2Ve57TdlP26b7Vm05) — after checkout the operator issues your key by email; present it as `Authorization: Bearer <key>` (or `X-Vara-Api-Key`) when your client connects.
- **Field Intel Report engagements** — a commissioned report built from a full-depth scan plus the governed interpretation layer (weak-signal identification, confidence and uncertainty, contradiction resolution, evidence-linked conclusions). Sealed Evidence Pilot: $15,000 first engagement, $25,000 standard, billed by invoice (50% to start, 50% on delivery). Contact: lattice.liminaljermo@gmail.com.

## The Lattice

This server is part of **the Lattice** — a governance-first cognitive architecture for AI ("cognitive constitution"): layered gates (coherence · attention budget · reversibility), mandatory per-signal lineage, and refusal on insufficient evidence treated as a governed success.

- **Live demo:** https://huggingface.co/spaces/Jeremysixx66/lattice-demo
- **Paper (SSRN, July 2026):** https://doi.org/10.2139/ssrn.7141439
- **Writing:** https://liminaljermo.substack.com
- **Spec bundle (Zenodo):** https://doi.org/10.5281/zenodo.23242183
- **Archive and source map (are.na):** https://www.are.na/jeremy-sebastian
- **ORCID:** https://orcid.org/0009-0000-0609-822X

## Goals

- Make the real Vara scan architecture callable (`vara_run_scan`)
- Provide read access to historical scans and the Vault / Veil corpus
- Preserve governance contracts (G1/G2/G3, consecutive recurrence, observation-aware Vault)
- Emit Operator-Tier Field Intel Reports as first-class outputs
- Remain deployable to public HTTPS endpoints (required by Grok custom connectors)

## Directory Layout

```
vara-mcp-server/
├── README.md
├── requirements.txt
├── vercel.json             # Vercel routing + function limits
├── api/
│   └── index.py            # Vercel Python entry (exposes FastAPI app)
├── src/
│   ├── __init__.py
│   ├── server.py           # FastAPI / MCP surface (/api/mcp)
│   ├── tools.py            # Tool implementations
│   ├── schemas.py          # JSON Schema definitions
│   └── config.py           # Paths & defaults
├── schemas/
│   └── tools.json
├── docs/
│   ├── ARCHITECTURE.md
│   └── DEPLOY.md
├── vendor/vara/            # Operational Vara package + historical data
└── data/
    └── README.md
```

## Deploy on Vercel

1. This repo is already structured for Vercel (`api/index.py` + `vercel.json`).
2. Set environment variables in the Vercel project:
   - `VARA_PACKAGE_PATH` = `/var/task/vendor/vara`
   - `VARA_DATA_ROOT`   = `/var/task/vendor/vara`
3. Deploy. Copy the production HTTPS URL.
4. In **Grok → Connectors → New → Custom** paste:

   ```
   https://<your-vercel-domain>/api/mcp
   ```

   (canonical-vault style path)

### Vercel realities

| Tool | Vercel suitability |
|------|--------------------|
| `vara_list_scans` | Excellent |
| `vara_get_scan` | Excellent |
| `vara_query_signals` | Excellent |
| `vara_get_veil_state` | Excellent |
| `vara_generate_fir` | Excellent |
| `vara_run_scan` | Risky on free/hobby (network-heavy). Better on Pro + Fluid or a long-running host. |

## Tools

| Tool | Description |
|------|-------------|
| `vara_run_scan` | Run a live scan for weak signals on a topic; returns a report + `scan_id` |
| `vara_list_scans` | List previous scans (instance-local archive) |
| `vara_get_scan` | Full report of a past scan by `scan_id` |
| `vara_query_signals` | Search signals across scans, with filters |
| `vara_get_veil_state` | The Veil watch list: held, too-weak signals and their trajectories |
| `vara_generate_fir` | Turn a scan into a readable Field Intel Report |

See `docs/ARCHITECTURE.md` and `docs/DEPLOY.md` for full detail.

[![M8ven Score](https://m8ven.ai/badge/mcp/kushkillerjsixx66/vara-mcp-server)](https://m8ven.ai/mcp/kushkillerjsixx66/vara-mcp-server)

[![M8ven Score](https://m8ven.ai/badge/mcp/kushkillerjsixx66-vara-mcp-server-18llln?v=3fb7042ea6c08d5fe5705537a872e398)](https://m8ven.ai/mcp/kushkillerjsixx66-vara-mcp-server-18llln)

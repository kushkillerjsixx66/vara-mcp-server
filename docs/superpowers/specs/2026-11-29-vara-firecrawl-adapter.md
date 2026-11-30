# Vara Firecrawl Adapter Design

**Status:** Approved by operator, 2026-11-29  
**Scope:** Direct Firecrawl API integration into Vara's existing harvesting pipeline.

## Goal
Make Firecrawl a real, optional acquisition provider for Vara, returning signals in Vara's established schema with source and retrieval provenance preserved.

## Architecture
A focused adapter in the vendored Vara package calls Firecrawl's Search API over the existing `httpx` dependency. It normalizes provider records into Vara's established harvested-signal representation. The existing plane dispatcher routes the `firecrawl` plane to the adapter; the scan orchestrator passes the explicit `use_firecrawl` setting through.

## Contract
- API credential: `FIRECRAWL_API_KEY`, read at call time from the process environment; never logged or returned.
- Provider: Firecrawl Search API, with a bounded request timeout and bounded result count.
- Inputs: scan keywords and sweep-depth context.
- Outputs: zero or more normalized Vara signals with `plane="firecrawl"`, stable source identity, original URL/title/content, retrieval timestamp, and provider provenance.
- Missing credentials, HTTP errors, rate limits, malformed payloads, and empty results must fail safely and must not crash unrelated planes.
- Firecrawl remains optional. Existing planes retain their behavior when Firecrawl is disabled.
- `use_firecrawl` participates in the configuration hash because it changes acquisition behavior.

## Governance constraints
- Preserve original source URLs and provider identity; do not fabricate source metadata.
- Retrieval is not validation: provider ranking or retrieval order must not be represented as Vara confidence or novelty.
- No automatic Vault promotion or canonical mutation.
- No scoring, clustering, Veil, Stumpy, or persistence changes.
- Feature must be reversible by disabling `use_firecrawl` or omitting the `firecrawl` plane.
- No deployment or production secret changes in this work.

## Acceptance
A mocked Firecrawl response, passed through a scan configured with `use_firecrawl=True` and the `firecrawl` plane, yields normal Vara signals carrying original-source provenance. Disabling the feature causes no Firecrawl request and leaves existing harvesting unchanged.


## Implementation refinement (2026-11-29)
Repository inspection found an existing direct adapter at `vendor/vara/firecrawl_search_harvester.py`. The implementation will extend this module rather than add a parallel `vara_firecrawl.py`. The current module's hard-coded `raw_velocity` / `novelty_score` and `plane="tech"` are not acceptable provenance or score semantics and must be corrected. Existing `requests` is already a declared dependency; use an injectable request client for deterministic tests. The direct Firecrawl provider remains the only network integration.

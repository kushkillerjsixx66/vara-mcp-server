# Vara Firecrawl Adapter Implementation Plan

> **Execution mode:** native, task-by-task, test-first.  
> **Branch:** `feat/vara-firecrawl-adapter`  
> **Spec:** `docs/superpowers/specs/2026-11-29-vara-firecrawl-adapter.md`

## Goal
Wire the existing direct Firecrawl adapter into Vara as an optional acquisition plane, with honest scores and preserved provenance.

## Architecture
Extend `vendor/vara/firecrawl_search_harvester.py` (already present) rather than adding a duplicate adapter. Register it in `vendor/vara/vara_harvesters.py`; pass `VaraConfig.use_firecrawl` through `stage_intake`; include the flag in the config hash.

## Global constraints
- API credential: `FIRECRAWL_API_KEY`, read at call time; never log or return it.
- Firecrawl is optional; missing credentials and provider failures return no Firecrawl signals without crashing unrelated planes.
- Preserve original URL, title, content, provider result ID where present, provider identity, and retrieval timestamp.
- Never assign confidence/novelty based on Firecrawl rank or fixed constants. Use Vara's existing keyword-relevance function where available; unknown publication time receives the existing neutral/unknown recency treatment.
- No Vault promotion, persistence, scoring algorithm, clustering, Veil, Stumpy, deployment, or production secret changes.
- Do not modify `main`.

## Task 1 — Adapter behavior (TDD)
**Modify:** `vendor/vara/firecrawl_search_harvester.py`  
**Create:** `tests/test_firecrawl_search_harvester.py`

- [ ] Write tests first for successful result normalization; exact original URL; `plane="firecrawl"`; stable source and observation identity; provider and retrieval metadata; keyword-derived relevance; neutral unknown recency; no hard-coded novelty; missing key; HTTP 401/403/429/5xx; timeout; malformed JSON/schema; empty response; duplicate URLs.
- [ ] Run focused tests and observe expected failures against the current adapter.
- [ ] Extend the existing adapter with injectable API key/client and bounded timeout/result count. Keep provider-specific parsing isolated.
- [ ] Run focused tests green.
- [ ] Commit: `feat: harden direct Firecrawl search adapter`.

## Task 2 — Plane dispatch (TDD)
**Modify:** `vendor/vara/vara_harvesters.py`  
**Create:** `tests/test_vara_firecrawl_dispatch.py`

- [ ] Test Firecrawl dispatch, forwarding keywords/sweep depth and preserving normalized dictionaries; unknown-plane behavior remains unchanged.
- [ ] Test that the Firecrawl plane is gated off unless `use_firecrawl=True`.
- [ ] Observe red, implement minimal registration and gate, run focused tests green.
- [ ] Commit: `feat: register optional Firecrawl plane`.

## Task 3 — Scan configuration wiring (TDD)
**Modify:** `vendor/vara/vara_scan.py`  
**Create:** `tests/test_vara_scan_firecrawl.py`

- [ ] Test that `stage_intake` forwards `use_firecrawl`, disabled scans make no Firecrawl request, enabled scans dispatch, and differing `use_firecrawl` values produce distinct config hashes.
- [ ] Observe red, implement the smallest pass-through and hash update, run focused tests green.
- [ ] Commit: `fix: wire Firecrawl scan configuration`.

## Task 4 — Integration and regression
**Create:** `tests/test_vara_firecrawl_integration.py`

- [ ] Mock Firecrawl HTTP at the adapter boundary and exercise config → intake → dispatcher → adapter → normalized signal.
- [ ] Verify enabled scan returns source-preserving Firecrawl signals; disabled scan makes zero provider calls; unrelated plane behavior is unchanged.
- [ ] Run all focused Firecrawl tests and the complete `pytest -q` suite.
- [ ] Review exact branch diff for scope, secret leakage, score honesty, lineage, and unintended state mutation.
- [ ] Commit integration-only changes if any; no empty commit.

## Completion and handoff
No PR, merge, production secret update, canonical promotion, or deployment is included. Report exact tests and outcomes. If the environment cannot execute the repository test suite, do not claim tests passed; stop and report the blocker.

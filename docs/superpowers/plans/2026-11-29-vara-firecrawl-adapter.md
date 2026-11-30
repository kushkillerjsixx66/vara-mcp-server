# Vara Firecrawl Adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a direct, optional Firecrawl Search API adapter to Vara's harvesting pipeline.

**Architecture:** A focused adapter in `vendor/vara/vara_firecrawl.py` uses the existing `httpx` dependency and `FIRECRAWL_API_KEY` environment variable. The existing harvester dispatcher and scan intake wire it into the existing signal schema without changing scoring, routing, or persistence.

**Tech Stack:** Python, httpx, pytest, existing Vara harvester dataclass/schema.

**Spec:** `docs/superpowers/specs/2026-11-29-vara-firecrawl-adapter.md`

## Global Constraints
- API credential is `FIRECRAWL_API_KEY`; never log or return it.
- Firecrawl remains optional and must not alter existing planes when disabled.
- Preserve original source URL/title/content and provider provenance.
- Retrieval rank is not a confidence, novelty, or quality score.
- No Vault promotion, persistence changes, scoring changes, deployment, or production secret changes.
- Work only on `feat/vara-firecrawl-adapter`; do not touch `main`.

## Review Focus
- Missing or whitespace-only API key: return an explicit safe no-result/error outcome; never make a network request.
- HTTP 401/403/429/5xx and timeout: report provider failure without crashing other planes.
- Empty, non-JSON, and schema-invalid response: return no signals and retain a diagnosable warning.
- Duplicate URLs and missing optional title/description: normalize deterministically without inventing source facts.
- Disabled Firecrawl plane/config: make zero Firecrawl requests and preserve existing plane results.

---

### Task 1: Add the isolated Firecrawl adapter

**Files:**
- Create: `vendor/vara/vara_firecrawl.py`
- Test: `tests/test_vara_firecrawl.py`

**Interfaces:**
- Produces `search_firecrawl(keywords: list[str], sweep_hours: int, *, api_key: str | None = None, client=None) -> list[dict]`.
- Each normalized result contains the existing Vara signal fields plus `provider="firecrawl"`, `provider_result_id` when supplied, and `retrieved_at`.
- Uses `httpx` and a bounded timeout; injected client/API key allow deterministic tests.

- [ ] **Step 1: Write failing tests** for successful normalization, original URL preservation, stable source identity, empty results, missing key, HTTP errors, timeout, malformed JSON/schema, and duplicate URL handling.
- [ ] **Step 2: Run** `pytest -q tests/test_vara_firecrawl.py`; verify failures are caused by the absent adapter/behavior.
- [ ] **Step 3: Implement** the adapter and response normalization. Keep provider-specific parsing inside this module. Do not derive relevance/confidence from Firecrawl ranking.
- [ ] **Step 4: Re-run** `pytest -q tests/test_vara_firecrawl.py`; expect all adapter tests to pass.
- [ ] **Step 5: Commit** as `feat: add isolated Firecrawl search adapter`.

### Task 2: Register the Firecrawl harvesting plane

**Files:**
- Modify: `vendor/vara/vara_harvesters.py`
- Test: `tests/test_vara_harvesters.py`

**Interfaces:**
- Add a `firecrawl` dispatch entry that delegates to `search_firecrawl`.
- Preserve the existing `harvest_plane(plane, keywords, sweep_hours, ...)` public interface and return shape.

- [ ] **Step 1: Write failing tests** proving `firecrawl` dispatches to the adapter, passes keywords and sweep depth, and returns normalized signals; unknown planes still return an empty list.
- [ ] **Step 2: Run** `pytest -q tests/test_vara_harvesters.py`; verify the Firecrawl dispatch test fails before implementation.
- [ ] **Step 3: Implement** the minimal dispatcher registration and imports.
- [ ] **Step 4: Re-run** `pytest -q tests/test_vara_harvesters.py`; expect pass and existing dispatcher tests unchanged.
- [ ] **Step 5: Commit** as `feat: register Firecrawl harvesting plane`.

### Task 3: Wire the explicit scan configuration

**Files:**
- Modify: `vendor/vara/vara_scan.py`
- Test: `tests/test_vara_scan_firecrawl.py`

**Interfaces:**
- `stage_intake(config)` must pass `use_firecrawl=config.use_firecrawl` to the harvest boundary (or equivalently gate the Firecrawl plane before dispatch).
- When `use_firecrawl=False`, the Firecrawl plane must not make a provider request.
- Include `use_firecrawl` in `VaraConfig.compute_hash()`.

- [ ] **Step 1: Write failing tests** for enabled scan dispatch, disabled scan no-call behavior, and distinct config hashes when `use_firecrawl` differs.
- [ ] **Step 2: Run** `pytest -q tests/test_vara_scan_firecrawl.py`; verify the wiring/hash assertions fail.
- [ ] **Step 3: Implement** the smallest configuration pass-through and explicit feature gate.
- [ ] **Step 4: Re-run** `pytest -q tests/test_vara_scan_firecrawl.py`; expect pass.
- [ ] **Step 5: Commit** as `fix: wire Firecrawl scan configuration`.

### Task 4: Regression and integration verification

**Files:**
- Test: `tests/test_vara_firecrawl_integration.py`
- Modify only if required: adapter/harvester/scan files from Tasks 1–3.

**Interfaces:**
- Exercises the path from `VaraConfig` through `stage_intake`, dispatcher, adapter, and normalized signal output with network calls mocked.

- [ ] **Step 1: Write failing integration tests** for an enabled Firecrawl scan producing source-preserving Vara signals and a disabled scan making zero Firecrawl calls.
- [ ] **Step 2: Run** `pytest -q tests/test_vara_firecrawl_integration.py`; verify the expected behavior is not yet satisfied.
- [ ] **Step 3: Implement** only the integration corrections needed; do not alter scoring, clustering, or persistence.
- [ ] **Step 4: Run focused tests:** `pytest -q tests/test_vara_firecrawl.py tests/test_vara_harvesters.py tests/test_vara_scan_firecrawl.py tests/test_vara_firecrawl_integration.py`.
- [ ] **Step 5: Run full suite:** `pytest -q`; record exact pass/fail/skip counts and any pre-existing failures.
- [ ] **Step 6: Review diff** to confirm only approved files changed and no secrets, Vault writes, deployment, or canonical promotion were introduced.
- [ ] **Step 7: Commit** as `test: verify Firecrawl scan integration` if the integration task introduced a distinct final change; otherwise do not create an empty commit.

## Handoff
Implementation remains on the dedicated feature branch. No pull request, merge, production secret update, or deployment is included in this plan.

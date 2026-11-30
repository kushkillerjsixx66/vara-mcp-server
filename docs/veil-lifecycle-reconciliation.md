# Veil lifecycle and durable reconciliation

## Lifecycle model

Vara's operational Veil keeps active records keyed by `signal_id`. Each active record has a `lifecycle_id` and an ordered observation history.

- `HELD`: active watch-list record.
- `PROMOTED`: terminal lifecycle that crossed the recurrence threshold.
- `EXPIRED`: terminal lifecycle that reached the missed-scan TTL.

When a lifecycle becomes terminal, it is moved to a stable tombstone key:

```text
__terminal__:<signal_id>:<lifecycle_id>
```

A later reappearance of the same signal can start a new active lifecycle with a new `lifecycle_id`. The previous terminal record remains available for audit and prevents an old distributed copy of that same lifecycle from being restored as HELD.

## Replay behavior

The `last_processed_scan` field makes repeated processing of the same scan ID idempotent for both sightings and missed-scan accounting. The ordered observation history records `held`, `sighting`, `missed`, and terminal transition events.

A scan that reports an acquisition failure for a plane passes that plane as unobserved. Held signals originating on an unobserved plane do not accrue a missed scan or advance their TTL. Other successfully observed planes continue normal missed-scan accounting. This prevents provider outages from being misinterpreted as evidence that a signal disappeared.

## Durable reconciliation

The durable backend merges Veil state by lifecycle identity:

1. Observation events are unioned by `(scan_id, event)`.
2. Terminal state takes precedence over a stale HELD copy of the same lifecycle.
3. A new lifecycle ID is not suppressed by an older lifecycle's tombstone.
4. Existing warm-instance state is reconciled with the durable snapshot during hydration, rather than only hydrating when the local file is absent.
5. A bounded post-write read/merge/write pass attempts to repair a concurrent overwrite.

The watch-list API returns only HELD records. Aggregate `lifecycle_counts` separately reports HELD, PROMOTED, and EXPIRED history present in the current snapshot.

## Consistency limitation

This is best-effort convergence, not strict linearizability. The current Blob and GitHub storage abstraction does not provide one shared atomic compare-and-swap or transaction primitive. A narrow race remains possible if two writers read the same snapshot and interleave their writes and repair passes. Strict cross-instance serialization requires backend conditional writes/transactions or an append-only event-log design.

Terminal tombstones are retained without automatic expiry. Removing one safely requires a future compaction protocol with a durable high-watermark proving that no live or recoverable instance can still write an older copy of that lifecycle; this repository does not yet have that coordination primitive. Expect the tombstone set to grow over time.

This module does not grant Vara Canonical Vault commit or canonization authority. Veil promotion remains an eligibility outcome; canonical mutation remains outside this runtime boundary.

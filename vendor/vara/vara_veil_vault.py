"""
VARA Veil + Vault — Mediation and Persistence Layer
Operator: JRM-01 @liminaljermo
Spec ref: Lattice Unified Spec §4, §8; Constitution Article VI

Signal routing:
  passed_signals   → Vault.commit() → Stumpy audit
  deferred_signals → Veil.hold()    → re-gate next cycle → Vault.commit()

Veil invariant (§4): prevents runaway recursion; softens divergence.
Vault invariant (Article VI): commit → review → canon lifecycle.
  No artifact may bypass the Vault.
  No canonized artifact may be deleted.

Reversibility First: deferred signals earn passage through recurrence,
not declaration. A signal recurring across 2+ consecutive scans passes Veil.
"""

import json
import os
import datetime
import hashlib
import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional

from vara_harvesters import _compute_signal_id

# ─── PATHS ───────────────────────────────────────────────────────────────────

VEIL_HOLD_PATH   = "veil_hold.json"       # deferred signals held between cycles
VAULT_PATH       = "vault_signals.json"   # committed signal store
VAULT_CANON_PATH = "vault_canon.json"     # canonized (immutable) signal store

# ─── RECURRENCE THRESHOLD ────────────────────────────────────────────────────
# A deferred signal must appear in N consecutive scans to earn Vault passage.

VEIL_RECURRENCE_THRESHOLD = 2
VEIL_MISSED_SCAN_TTL = 3

# ─── DATA STRUCTURES ─────────────────────────────────────────────────────────

@dataclass
class VeilEntry:
    source_id:        str
    signal:           dict
    first_seen_scan:  str
    last_seen_scan:   str
    observation_id:   str = ""
    signal_id:        str = ""
    recurrence_count: int  = 1
    consecutive_scans: int = 1
    missed_scans:     int  = 0
    status:           str  = "HELD"   # HELD | PROMOTED | EXPIRED
    # Ordered sighting lineage: one record per distinct scan that observed
    # this signal ({scan_id, timestamp, event}), so a promotion can be
    # replayed from the record instead of inferred from counters.
    observations:     list = field(default_factory=list)
    lifecycle_id:     str = ""
    updated_at:       str = ""
    last_processed_scan: str = ""


@dataclass
class VaultEntry:
    vault_id:     str
    source_id:    str
    observation_id: str
    signal_id:    str
    scan_id:      str
    committed_at: str
    signal:       dict
    origin:       str                    # "passed" | "veil_promoted"
    observations: list = field(default_factory=list)
    canonized:    bool           = False
    canonized_at: Optional[str] = None


@dataclass
class VeilReport:
    veil_id:          str
    scan_id:          str
    timestamp:        str
    held_incoming:    int
    promoted:         int
    held_over:        int
    expired:          int
    promoted_signals: list
    held_entries:     list


@dataclass
class VaultReport:
    vault_id:        str
    scan_id:         str
    timestamp:       str
    committed:       int
    total_vault_size: int
    new_entries:     list


# ─── VEIL ────────────────────────────────────────────────────────────────────

def load_veil_hold() -> dict:
    """Load held signals from prior cycles."""
    if not os.path.exists(VEIL_HOLD_PATH):
        return {}
    try:
        with open(VEIL_HOLD_PATH, "r") as f:
            raw = json.load(f)
        entries = {}
        for k, value in raw.items():
            # Older holds predate missed_scans. Default it during migration
            # rather than invalidating the entire persisted hold file.
            value.setdefault("missed_scans", 0)
            value.setdefault("observations", [])
            value.setdefault("consecutive_scans", 1 if value.get("recurrence_count", 1) else 0)
            entry = VeilEntry(**value)
            if not entry.lifecycle_id:
                entry.lifecycle_id = f"legacy:{entry.first_seen_scan}"
            if not entry.updated_at:
                entry.updated_at = entry.last_seen_scan or entry.first_seen_scan
            if not entry.last_processed_scan:
                entry.last_processed_scan = entry.last_seen_scan or entry.first_seen_scan
            # Legacy holds predate signal_id. Reconstruct a lexical signal
            # identity so recurrence can migrate away from URL/title identity.
            if not entry.signal_id:
                entry.signal_id = _compute_signal_id(
                    entry.signal.get("plane", ""),
                    entry.signal.get("title", ""),
                    entry.signal.get("content", ""),
                )
            if not entry.observation_id:
                entry.observation_id = entry.signal.get("observation_id", "")
            if entry.status in {"PROMOTED", "EXPIRED"}:
                terminal_key = k if str(k).startswith("__terminal__:") else _veil_tombstone_key(entry)
                entries[terminal_key] = entry
            else:
                entries[entry.signal_id or k] = entry
        return entries
    except (json.JSONDecodeError, TypeError, KeyError):
        return {}


def _veil_tombstone_key(entry: VeilEntry) -> str:
    return f"__terminal__:{entry.signal_id}:{entry.lifecycle_id}"


def save_veil_hold(hold: dict) -> None:
    """Persist active holds and terminal lifecycle tombstones."""
    serializable = {k: asdict(v) for k, v in hold.items()}
    with open(VEIL_HOLD_PATH, "w") as f:
        json.dump(serializable, f, indent=2)


def run_veil(
    deferred_signals: list,
    scan_id: str,
    unobserved_planes: Optional[list[str]] = None,
    observed_planes: Optional[list[str]] = None,
) -> VeilReport:
    """
    Process deferred signals through the Veil.

    Active HELD records remain keyed by signal_id. PROMOTED and EXPIRED
    lifecycle records move to durable tombstone keys. A later reappearance
    starts a new lifecycle, while stale distributed copies of the old HELD
    lifecycle can be rejected during durable reconciliation.
    """
    hold = load_veil_hold()
    timestamp = datetime.datetime.utcnow().isoformat()
    promoted = []
    expired = 0
    # A failed acquisition plane is not evidence of signal absence. Do not
    # advance missed-scan TTL for held signals originating on those planes.
    unobserved = {str(plane) for plane in (unobserved_planes or [])}
    # A plane the scan never requested is not evidence of absence either
    # (operator ruling 2026-11-30): when the caller names the planes it
    # actually observed, missed-scan TTL accrues only on those planes.
    # Callers that pass no observed set keep the legacy behaviour (every
    # non-failed plane accrues).
    observed = None if observed_planes is None else {
        str(plane) for plane in observed_planes
    }

    deduped: dict = {}
    for signal in deferred_signals:
        sid = signal.get("signal_id") or _compute_signal_id(
            signal.get("plane", ""), signal.get("title", ""), signal.get("content", "")
        )
        if sid not in deduped:
            deduped[sid] = signal

    for key, entry in list(hold.items()):
        if key.startswith("__terminal__:") or entry.status != "HELD":
            continue
        signal_plane = str((entry.signal or {}).get("plane") or "")
        if signal_plane in unobserved:
            continue
        if observed is not None and signal_plane not in observed:
            continue
        if entry.signal_id not in deduped and scan_id != entry.last_processed_scan:
            entry.missed_scans += 1
            entry.consecutive_scans = 0
            entry.last_processed_scan = scan_id
            entry.updated_at = timestamp
            entry.observations.append({
                "scan_id": scan_id, "timestamp": timestamp, "event": "missed"
            })
            if entry.missed_scans >= VEIL_MISSED_SCAN_TTL:
                entry.status = "EXPIRED"
                expired += 1

    for sid, signal in deduped.items():
        entry = hold.get(sid)
        if entry is not None and entry.status == "HELD":
            if scan_id != entry.last_processed_scan:
                entry.recurrence_count += 1
                entry.consecutive_scans += 1
                entry.missed_scans = 0
                entry.last_seen_scan = scan_id
                entry.last_processed_scan = scan_id
                entry.updated_at = timestamp
                entry.signal = signal
                entry.observations.append({
                    "scan_id": scan_id, "timestamp": timestamp, "event": "sighting"
                })
                if entry.consecutive_scans >= VEIL_RECURRENCE_THRESHOLD:
                    entry.status = "PROMOTED"
                    entry.observations.append({
                        "scan_id": scan_id, "timestamp": timestamp, "event": "promoted"
                    })
                    signal["veil_observations"] = list(entry.observations)
                    signal["veil_first_seen_scan"] = entry.first_seen_scan
                    signal["veil_last_seen_scan"] = entry.last_seen_scan
                    promoted.append(signal)
            continue

        # A previous terminal lifecycle remains under its tombstone key.
        # Reappearance therefore starts a distinct lifecycle.
        hold[sid] = VeilEntry(
            source_id=signal.get("source_id", ""),
            signal=signal,
            observation_id=signal.get("observation_id", ""),
            signal_id=sid,
            first_seen_scan=scan_id,
            last_seen_scan=scan_id,
            recurrence_count=1,
            consecutive_scans=1,
            missed_scans=0,
            status="HELD",
            observations=[{"scan_id": scan_id, "timestamp": timestamp, "event": "held"}],
            lifecycle_id=str(uuid.uuid4()),
            updated_at=timestamp,
            last_processed_scan=scan_id,
        )

    for key, entry in list(hold.items()):
        if entry.status in {"PROMOTED", "EXPIRED"} and not key.startswith("__terminal__:"):
            hold.pop(key, None)
            hold[_veil_tombstone_key(entry)] = entry

    save_veil_hold(hold)
    active_entries = [
        asdict(entry) for key, entry in hold.items()
        if not key.startswith("__terminal__:") and entry.status == "HELD"
    ]

    return VeilReport(
        veil_id=str(uuid.uuid4()),
        scan_id=scan_id,
        timestamp=timestamp,
        held_incoming=len(deferred_signals),
        promoted=len(promoted),
        held_over=len(active_entries),
        expired=expired,
        promoted_signals=promoted,
        held_entries=active_entries,
    )


# ─── VAULT ───────────────────────────────────────────────────────────────────

def load_vault() -> list:
    """Load existing vault entries."""
    if not os.path.exists(VAULT_PATH):
        return []
    try:
        with open(VAULT_PATH, "r") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError):
        return []


def save_vault(entries: list) -> None:
    with open(VAULT_PATH, "w") as f:
        json.dump(entries, f, indent=2)
# ─── OPERATOR PORT NOTE (Fork 2, 2026-10-23) ─────────────────────────────
# This vendored copy of the canonical veil/vault module WITHHOLDS three
# canonical entry points, per the server repo's governance boundary
# (tests/test_canonical_vara.py: the operational layer records
# dispositions; it does not route or commit):
#   - route_signals        (canonical: scan-internal routing + commit)
#   - commit_to_vault      (canonical: immediate corpus commit)
#   - canonize_vault_entry (canonical: canonization)
# Everything else is canonical verbatim: Veil hold, trajectories,
# recurrence promotion REPORTING via run_veil (promotions surface as
# records for the governing layer; no write is performed here).
# ──────────────────────────────────────────────────────────────────────────

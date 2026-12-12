"""Governed Veil promotion path — first-class deliverable.

Operator ruling 2026-12-12 (transition-veil-promotion-d25): canonical
main's evidence-only Veil rule. Recurrence is evidence only, never
authority. Promotion happens ONLY by an explicit governed transition —
never automatically on a counter.

This module is that transition. It is deliberately separate from the
scan path (``vendor/vara/vara_veil_vault.py``) and from the annotation
layers (``src/governance.py``, ``src/canonical_veil.py``):

- The **review queue** lists held signals that have recurred at the
  threshold, WITH their full observation history, so a signal is
  reviewable before it can be promoted. Legacy PROMOTED tombstones —
  promoted under the retired auto-promote rule — enter the same queue
  as "promoted under the old rule, awaiting disposition". Nothing is
  grandfathered, nothing is silently deleted.
- The **explicit transition** (``decide``) is the only way a Veil entry
  changes terminal state by promotion. It requires a named reviewer and
  a reason, records one decision per promotion (signal id, reviewer,
  reason, commit decision, review_by, resume_condition), and writes
  that record to an append-only decision ledger. A Vault commit is
  NEVER executed here: a ``vault_commit_requested`` decision records a
  handoff request for the canonical Vault pipeline
  (``eligible_not_executed``, dispatch ``canonical_vault_pipeline_required``).
- **Compaction** (``compact_tombstones``) is the only way terminal
  tombstones are removed, and only with a recorded disposition, explicit
  confirmation, and a backup archive written first.

No function in this module runs a scan, harvests, or writes to any
Vault. All state changes go through ``decide`` / ``compact_tombstones``
and are recorded in the ledger before the state file is written.
"""

from __future__ import annotations

import datetime
import json
import os
import uuid
from typing import Any

# Review threshold: mirrors VEIL_RECURRENCE_THRESHOLD in
# vendor/vara/vara_veil_vault.py. A HELD signal reaching this many
# consecutive sightings becomes due for review. The threshold grants
# no authority.
VEIL_REVIEW_THRESHOLD = 2

# The August 2026 package seed every live Veil entry still carries.
# Used only to label seeded state honestly (see state_source()).
SEED_SCAN_ID = "e1def489-b10c-4a9b-8df8-6b30ccf97e36"

DECISIONS_FILENAME = "veil_promotion_decisions.json"
TOMBSTONE_ARCHIVE_FILENAME = "veil_tombstone_archive.json"

DECISIONS = ("promote", "demote", "expire")
COMMIT_DECISIONS = ("no_commit", "vault_commit_requested")


# ─── State loading ───────────────────────────────────────────────────────────

def load_hold(hold_path: str | os.PathLike) -> dict:
    """Load Veil hold state (active entries + terminal tombstones)."""
    path = str(hold_path)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError, ValueError):
        return {}


def save_hold(hold: dict, hold_path: str | os.PathLike) -> None:
    with open(str(hold_path), "w", encoding="utf-8") as f:
        json.dump(hold, f, indent=2, default=str)


def load_decisions(decisions_path: str | os.PathLike) -> list:
    path = str(decisions_path)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, list) else []
    except (json.JSONDecodeError, OSError, ValueError):
        return []


def save_decisions(decisions: list, decisions_path: str | os.PathLike) -> None:
    with open(str(decisions_path), "w", encoding="utf-8") as f:
        json.dump(decisions, f, indent=2, default=str)


def state_source(hold: dict) -> dict:
    """Label Veil state honestly: seeded seed replay vs live state.

    Returns {"source": "seeded" | "live", "note": str}. "seeded" only
    when every entry is the August 2026 package seed (first_seen ==
    last_seen == the seed scan, recurrence_count 1, no live
    observations). Any entry advanced by a real scan makes the state
    "live". An empty hold is "live" (empty, not seeded).
    """
    entries = [e for e in hold.values() if isinstance(e, dict)]
    if not entries:
        return {
            "source": "live",
            "note": "Veil hold is empty; no seeded entries remain.",
        }
    seeded = all(
        entry.get("first_seen_scan") == SEED_SCAN_ID
        and entry.get("last_seen_scan") == SEED_SCAN_ID
        and int(entry.get("recurrence_count") or 1) == 1
        and not (entry.get("observations") or [])
        for entry in entries
    )
    if seeded:
        return {
            "source": "seeded",
            "note": (
                "Veil state is the August 2026 package seed "
                f"({SEED_SCAN_ID}); no scan has advanced it. "
                "Treat every entry as a seed replay, not current state."
            ),
        }
    return {
        "source": "live",
        "note": "Veil state has been advanced by scans after the August 2026 seed.",
    }


# ─── Review queue ────────────────────────────────────────────────────────────

def _review_entry(key: str, entry: dict) -> dict:
    signal = entry.get("signal") or {}
    status = str(entry.get("status") or "HELD")
    legacy = bool(entry.get("legacy_promotion")) or status == "PROMOTED"
    if legacy:
        review_reason = "promoted_under_old_rule"
    else:
        review_reason = "recurrence_threshold_reached"
    return {
        "signal_id": entry.get("signal_id") or signal.get("signal_id") or key,
        "source_id": entry.get("source_id") or signal.get("source_id") or "",
        "signal": signal,
        "plane": signal.get("plane") or "",
        "status": status,
        "legacy_promotion": legacy,
        "review_reason": review_reason,
        "disposition": (
            "awaiting_review" if legacy else entry.get("disposition") or "awaiting_review"
        ),
        "recurrence_count": int(entry.get("recurrence_count") or 0),
        "consecutive_scans": int(entry.get("consecutive_scans") or 0),
        "missed_scans": int(entry.get("missed_scans") or 0),
        "first_seen_scan": entry.get("first_seen_scan") or "",
        "last_seen_scan": entry.get("last_seen_scan") or "",
        "lifecycle_id": entry.get("lifecycle_id") or "",
        # Full observation history: sightings, scans, missed-scan TTL
        # state. A signal must be reviewable before it can be promoted.
        "observations": list(entry.get("observations") or []),
        "updated_at": entry.get("updated_at") or "",
    }


def review_queue(hold: dict) -> list[dict]:
    """Held signals due for a governed decision, with full history.

    Includes: (a) HELD entries at the review threshold
    (consecutive_scans >= VEIL_REVIEW_THRESHOLD, or flagged
    review_due), and (b) legacy PROMOTED tombstones — promoted under
    the retired auto-promote rule, awaiting disposition. Governed-
    promoted tombstones are listed too, with their decision reference,
    so a promotion can be audited after the fact.
    """
    queue: list[dict] = []
    for key, entry in hold.items():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "HELD")
        is_terminal = str(key).startswith("__terminal__:")
        if status == "HELD":
            if (
                int(entry.get("consecutive_scans") or 0) >= VEIL_REVIEW_THRESHOLD
                or bool(entry.get("review_due"))
            ):
                queue.append(_review_entry(key, entry))
        elif status in {"PROMOTED", "GOVERNED_PROMOTED"}:
            queue.append(_review_entry(key, entry))
        elif is_terminal and status == "EXPIRED":
            # Expired tombstones are not reviewable; they are listed
            # only via compact_tombstones' dry run, not the queue.
            continue
    queue.sort(key=lambda item: (item["review_reason"], item["signal_id"]))
    return queue


def promotion_allowed(signal_id: str, decisions_path: str | os.PathLike) -> bool:
    """Is there a live, un-superseded governed promote decision for this signal?

    This is the real check behind ``promotion_allowed`` in
    src/canonical_vara.py: reachable only through a recorded decision,
    never hardcoded. A later demote/expire decision for the same
    signal supersedes an earlier promote.
    """
    decisions = load_decisions(decisions_path)
    allowed = False
    for record in decisions:
        if not isinstance(record, dict):
            continue
        if str(record.get("signal_id") or "") != str(signal_id):
            continue
        if record.get("decision") == "promote":
            allowed = True
        elif record.get("decision") in {"demote", "expire"}:
            allowed = False
    return allowed


# ─── Explicit governed transition ────────────────────────────────────────────

def _find_entry(hold: dict, signal_id: str) -> tuple[str | None, dict | None]:
    for key, entry in hold.items():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("signal_id") or "") == str(signal_id):
            return key, entry
        signal = entry.get("signal") or {}
        if str(signal.get("signal_id") or "") == str(signal_id):
            return key, entry
    return None, None


def _tombstone_key(entry: dict) -> str:
    return f"__terminal__:{entry.get('signal_id')}:{entry.get('lifecycle_id')}"


def decide(
    signal_id: str,
    decision: str,
    reviewer: str,
    reason: str,
    *,
    hold_path: str | os.PathLike,
    decisions_path: str | os.PathLike,
    commit_decision: str = "no_commit",
    review_by: str | None = None,
    resume_condition: str | None = None,
) -> dict:
    """Execute one explicit governed Veil transition. No silent writes.

    decision: "promote" | "demote" | "expire".
      - promote: only for a signal in the review queue. Moves the entry
        to a GOVERNED_PROMOTED tombstone. commit_decision records the
        Vault-commit choice: "no_commit" (explicit, with reason) or
        "vault_commit_requested" (a handoff request for the canonical
        Vault pipeline — eligible_not_executed, never executed here).
      - demote: only for a legacy/governed PROMOTED tombstone. Returns
        the entry to HELD under a NEW lifecycle (observations preserved
        plus a "demoted" event); it must recur again before it is
        reviewable.
      - expire: for a HELD review-due entry, or a legacy tombstone.
        Moves it to an EXPIRED tombstone by review.
    reviewer and reason are required and recorded. The decision record
    is written to the ledger BEFORE the state file is written, so a
    crash cannot leave a state change without its record.
    Returns the decision record.
    """
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}, got {decision!r}")
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required: promotion is a governed transition, not an anonymous act")
    if not str(reason or "").strip():
        raise ValueError("reason is required: a governed transition must state why")
    if commit_decision not in COMMIT_DECISIONS:
        raise ValueError(f"commit_decision must be one of {COMMIT_DECISIONS}, got {commit_decision!r}")
    if decision == "promote" and commit_decision == "vault_commit_requested" and not str(review_by or "").strip():
        raise ValueError("review_by is required when a Vault commit is requested: the handoff must name who reviews it")

    hold = load_hold(hold_path)
    queue = review_queue(hold)
    queued_ids = {item["signal_id"] for item in queue}
    key, entry = _find_entry(hold, signal_id)
    if entry is None:
        raise ValueError(f"no Veil entry for signal_id {signal_id!r}")
    if str(signal_id) not in queued_ids:
        raise ValueError(
            f"signal {signal_id!r} is not in the review queue: "
            "promotion requires recurrence at the review threshold "
            "or a legacy promotion awaiting disposition"
        )

    timestamp = datetime.datetime.utcnow().isoformat()
    prior_status = str(entry.get("status") or "HELD")
    decision_id = str(uuid.uuid4())
    record: dict[str, Any] = {
        "decision_id": decision_id,
        "timestamp": timestamp,
        "signal_id": str(signal_id),
        "decision": decision,
        "reviewer": str(reviewer).strip(),
        "reason": str(reason).strip(),
        "commit_decision": commit_decision,
        "review_by": review_by,
        "resume_condition": resume_condition,
        "prior_status": prior_status,
        "lifecycle_id": entry.get("lifecycle_id") or "",
        "prior_observation_count": len(entry.get("observations") or []),
    }
    if decision == "promote" and commit_decision == "vault_commit_requested":
        record["vault_handoff"] = {
            "type": "vault_promotion_request",
            "source": "vara_veil_promotion",
            "target": "canonical_vault_pipeline",
            "status": "eligible_not_executed",
            "authority": "canonical_vault",
            "execution": {"requested": False, "executed": False, "committed": False},
            "reason": (
                "The governed promotion path records promotion eligibility "
                "and carries the payload, but it is not the canonical Vault "
                "pipeline and does not execute or commit promotion."
            ),
            "dispatch": "canonical_vault_pipeline_required",
        }

    # Apply the state change, then record the decision in the ledger
    # BEFORE writing state, so a state change never exists without
    # its record.
    if decision == "promote":
        entry["status"] = "GOVERNED_PROMOTED"
        entry["review_due"] = False
        entry["legacy_promotion"] = False
        entry["governed_decision_id"] = decision_id
        entry["observations"] = list(entry.get("observations") or []) + [
            {"scan_id": "", "timestamp": timestamp, "event": "governed_promoted", "decision_id": decision_id}
        ]
        entry["updated_at"] = timestamp
        hold.pop(key, None)
        hold[_tombstone_key(entry)] = entry
    elif decision == "demote":
        entry["status"] = "HELD"
        entry["review_due"] = False
        entry["legacy_promotion"] = False
        entry["governed_decision_id"] = decision_id
        entry["recurrence_count"] = 1
        entry["consecutive_scans"] = 1
        entry["missed_scans"] = 0
        entry["observations"] = list(entry.get("observations") or []) + [
            {"scan_id": "", "timestamp": timestamp, "event": "demoted", "decision_id": decision_id}
        ]
        entry["lifecycle_id"] = str(uuid.uuid4())
        entry["updated_at"] = timestamp
        hold.pop(key, None)
        hold[str(entry.get("signal_id"))] = entry
    else:  # expire
        entry["status"] = "EXPIRED"
        entry["review_due"] = False
        entry["governed_decision_id"] = decision_id
        entry["observations"] = list(entry.get("observations") or []) + [
            {"scan_id": "", "timestamp": timestamp, "event": "expired_by_review", "decision_id": decision_id}
        ]
        entry["updated_at"] = timestamp
        hold.pop(key, None)
        hold[_tombstone_key(entry)] = entry

    decisions = load_decisions(decisions_path)
    decisions.append(record)
    save_decisions(decisions, decisions_path)
    save_hold(hold, hold_path)
    return record


# ─── Tombstone compaction ────────────────────────────────────────────────────

def compact_tombstones(
    *,
    hold_path: str | os.PathLike,
    decisions_path: str | os.PathLike,
    archive_path: str | os.PathLike,
    reviewer: str,
    reason: str,
    dry_run: bool = True,
    confirm: bool = False,
) -> dict:
    """Remove terminal tombstones that have a recorded disposition.

    Eligible: terminal entries (GOVERNED_PROMOTED / EXPIRED / legacy
    PROMOTED) whose lifecycle has a recorded decide() record. Entries
    without a disposition decision are NEVER removed — an unreviewed
    tombstone is evidence, not garbage. Removal requires confirm=True
    plus a named reviewer and reason; dry_run (the default) only lists
    what would be removed. Before any removal, the removed entries are
    appended to the tombstone archive file (reversibility): compaction
    is undoable from the archive.
    """
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required for tombstone compaction")
    if not str(reason or "").strip():
        raise ValueError("reason is required for tombstone compaction")
    if not dry_run and not confirm:
        raise ValueError("compaction requires confirm=True (dry_run=False alone never removes)")

    hold = load_hold(hold_path)
    decisions = load_decisions(decisions_path)
    decided_lifecycles = {
        (str(record.get("signal_id") or ""), str(record.get("lifecycle_id") or ""))
        for record in decisions
        if isinstance(record, dict) and record.get("decision") in DECISIONS
    }
    eligible: list[dict] = []
    for key, entry in hold.items():
        if not isinstance(entry, dict):
            continue
        if not str(key).startswith("__terminal__"):
            continue
        identity = (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or ""),
        )
        if identity in decided_lifecycles:
            eligible.append({"key": key, "signal_id": identity[0], "lifecycle_id": identity[1], "status": entry.get("status")})

    result: dict[str, Any] = {
        "reviewer": str(reviewer).strip(),
        "reason": str(reason).strip(),
        "dry_run": bool(dry_run),
        "eligible_count": len(eligible),
        "eligible": eligible,
        "removed": [],
        "archive_path": str(archive_path),
    }
    if dry_run:
        return result

    removed_entries = []
    for item in eligible:
        removed_entries.append(hold.pop(item["key"]))
    if removed_entries:
        archive: list = []
        if os.path.exists(str(archive_path)):
            try:
                with open(str(archive_path), "r", encoding="utf-8") as f:
                    archive = json.load(f) or []
            except (json.JSONDecodeError, OSError, ValueError):
                archive = []
        archive.extend(removed_entries)
        with open(str(archive_path), "w", encoding="utf-8") as f:
            json.dump(archive, f, indent=2, default=str)
        save_hold(hold, hold_path)
    result["removed"] = [
        {"signal_id": item["signal_id"], "lifecycle_id": item["lifecycle_id"], "status": item["status"]}
        for item in eligible
    ]
    result["archived_count"] = len(removed_entries)
    return result

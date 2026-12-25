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


# ─── Veil #1 restore (2026-12-18) ──────────────────────────────────────────
# Governed repair for the diagnostic-scan expiry (diagnosis
# ~/workspace/fir-032-diag/veil-merge-semantics-2026-12-18.md, R1–R3):
# three Dec 18 diagnostic scans advanced Veil state as if they were FIR
# cycles and expired 171 HELD entries that were at missed_scans=2 after
# FIR-031. The first diagnostic scan landed the killing miss (2 → 3);
# the other two never touched them (run_veil skips terminal keys).
#
# restore_veil() is the ONLY way those tombstones come back, and it is
# a governed transition in the decide()/compact_tombstones() pattern:
# reviewer + reason required, one decision record per execution, and
# the decision ledger is written BEFORE the state file — a crash cannot
# leave a state change without its record. Dry-run is the default and
# writes nothing; it enumerates tombstones server-side from the hold
# file (no 100-entry read-tool cap), so it is the authority for the
# entries a client-side read cannot enumerate.
#
# Selector (never hardcoded counts — the tool computes them from live
# tombstones):
#   restore — EXPIRED tombstones under
#     __terminal__:<signal_id>:<lifecycle_id>
#     whose observations end with a missed observation on one of the
#     caller-supplied diagnostic scan ids and whose last_processed_scan
#     is a diagnostic scan, in one of two shapes — both killed purely
#     by diagnostic scans:
#       standard — pre-diagnostic missed_scans was exactly 2, and the
#         pre-diagnostic observations are all non-diagnostic misses
#         (killed by the first diagnostic scan). Restored state:
#         status HELD, keyed by signal_id, missed_scans=2,
#         last_processed_scan=FIR-031, plus a "restored" observation
#         recording the ruling.
#       fresh — pre-diagnostic missed_scans was 0 and the tombstone
#         missed all three diagnostic scans (trailing == TTL), with
#         pre-diagnostic observations holding no diagnostic-scan
#         observation (killed by the diagnostic sequence as a whole).
#         Restored state: status HELD, missed_scans=0 — its
#         pre-diagnostic state — last_processed_scan=FIR-031, plus a
#         "restored" observation. (Found live Dec 25: 15 tombstones
#         with pre_missed=0, trailing=3. The as-built selector knew
#         only the standard shape, so the 15 blocked every execute
#         as mismatches; the dry-run then reported 156 restorable
#         of the ruled 171.) The 412 entries expired by the
#     Dec 13 targeted scans are NOT restored — their last miss is on a
#     non-diagnostic scan, so the selector never matches them, and the
#     rule that expired them was working as designed.
#   purge — HELD entries whose first_seen_scan is one of the diagnostic
#     scans (diagnostic-origin holds, never FIR deferrals — including
#     the 2 HELD review-due entries, which are diagnostic artifacts).
#     Purged entries are removed from the active hold; their full
#     payloads are recorded in the decision ledger (reversibility).
#   never touched — legacy PROMOTED / GOVERNED_PROMOTED tombstones
#     (the 183). The selector excludes them by status, and execute
#     mode aborts if one ever appears in either set.
# TTL stays 3 (VEIL_MISSED_SCAN_TTL, mirrored from
# vendor/vara/vara_veil_vault.py). The evidence-only Veil rule is
# unchanged: restore_veil never promotes anything; run_veil still
# never promotes.

FIR031_SCAN_ID = "aea77cfc-e36c-4439-a753-3ef9562741fb"
RESTORED_MISSED_SCANS = 2
VEIL_MISSED_SCAN_TTL = 3


def _trailing_diagnostic_misses(observations: list, diagnostic_scan_ids: set) -> int:
    """Consecutive missed observations on diagnostic scans, from the end."""
    count = 0
    for obs in reversed(observations or []):
        if (
            isinstance(obs, dict)
            and obs.get("event") == "missed"
            and str(obs.get("scan_id") or "") in diagnostic_scan_ids
        ):
            count += 1
        else:
            break
    return count


def _classify_restore(hold: dict, diagnostic_scan_ids: set) -> dict:
    """Compute the restore / purge sets from live hold state.

    Returns restore summaries, purge summaries, mismatches (terminal
    EXPIRED entries that look diagnostic-adjacent but fail a selector
    check — execute mode refuses to run while any exist), and
    recomputed counters. No state is written here.
    """
    restore: list[dict] = []
    purge: list[dict] = []
    mismatches: list[dict] = []
    legacy_untouched = 0
    expired_not_restored = 0
    held_before = 0

    for key, entry in hold.items():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "")
        if status in {"PROMOTED", "GOVERNED_PROMOTED"} or bool(entry.get("legacy_promotion")):
            legacy_untouched += 1
            continue
        if str(key).startswith("__terminal__"):
            if status != "EXPIRED":
                continue
            expired_not_restored += 1
            sid = str(entry.get("signal_id") or "")
            lifecycle = str(entry.get("lifecycle_id") or "")
            observations = list(entry.get("observations") or [])
            trailing = _trailing_diagnostic_misses(observations, diagnostic_scan_ids)
            missed = int(entry.get("missed_scans") or 0)
            pre_missed = missed - trailing
            pre_obs = observations[: len(observations) - trailing] if trailing else observations
            # Two restorable shapes — both killed purely by diagnostic
            # scans. The standard shape is the as-built selector; the
            # fresh shape is the live Dec 25 finding (15 tombstones at
            # pre_missed=0, trailing=3, killed by missing all three
            # diagnostic scans). Each restores to its own
            # pre-diagnostic missed_scans, not a uniform constant.
            last_is_diag = str(entry.get("last_processed_scan") or "") in diagnostic_scan_ids
            first_is_diag = str(entry.get("first_seen_scan") or "") in diagnostic_scan_ids
            key_ok = str(key) == f"__terminal__:{sid}:{lifecycle}"
            pre_obs_all_misses = len(pre_obs) == pre_missed and all(
                isinstance(o, dict)
                and o.get("event") == "missed"
                and str(o.get("scan_id") or "") not in diagnostic_scan_ids
                for o in pre_obs
            )
            pre_obs_no_diag = all(
                isinstance(o, dict)
                and str(o.get("scan_id") or "") not in diagnostic_scan_ids
                for o in pre_obs
            )
            standard = (
                trailing >= 1
                and pre_missed == RESTORED_MISSED_SCANS
                and last_is_diag
                and not first_is_diag
                and key_ok
                and pre_obs_all_misses
            )
            fresh = (
                trailing == VEIL_MISSED_SCAN_TTL
                and pre_missed == 0
                and last_is_diag
                and not first_is_diag
                and key_ok
                and pre_obs_no_diag
            )
            if standard or fresh:
                expired_not_restored -= 1
                restore.append(
                    {
                        "signal_id": sid,
                        "lifecycle_id": lifecycle,
                        "tombstone_key": str(key),
                        "plane": (entry.get("signal") or {}).get("plane") or "",
                        "missed_scans_before_restore": missed,
                        "missed_scans_restored": pre_missed,
                        "last_processed_scan_restored": "",
                        "first_seen_scan": entry.get("first_seen_scan") or "",
                        "observations_kept": pre_obs,
                    }
                )
                continue
            problems: list[str] = []
            if trailing < 1:
                problems.append("last observation is not a diagnostic miss")
            if pre_missed != RESTORED_MISSED_SCANS:
                problems.append(
                    f"pre-diagnostic missed_scans={pre_missed} != {RESTORED_MISSED_SCANS}"
                )
            if str(entry.get("last_processed_scan") or "") not in diagnostic_scan_ids:
                problems.append("last_processed_scan is not a diagnostic scan")
            if str(entry.get("first_seen_scan") or "") in diagnostic_scan_ids:
                problems.append("first_seen_scan is a diagnostic scan")
            if str(key) != f"__terminal__:{sid}:{lifecycle}":
                problems.append("tombstone key does not match signal_id:lifecycle_id")
            if len(pre_obs) != pre_missed or any(
                not isinstance(o, dict)
                or o.get("event") != "missed"
                or str(o.get("scan_id") or "") in diagnostic_scan_ids
                for o in pre_obs
            ):
                problems.append(
                    "pre-diagnostic observations are not all non-diagnostic misses"
                )
            if problems:
                # Only diagnostic-adjacent failures are mismatches: a
                # tombstone whose last miss is on a non-diagnostic scan
                # (e.g. the 412 from the Dec 13 targeted scans) is an
                # expected exclusion, not a mismatch.
                if trailing >= 1 or str(entry.get("last_processed_scan") or "") in diagnostic_scan_ids:
                    mismatches.append(
                        {
                            "signal_id": sid,
                            "tombstone_key": str(key),
                            "problems": problems,
                        }
                    )
                continue
            # No problems here is unreachable: an entry with no
            # problems satisfies the standard shape, which the check
            # above already restored. (Kept explicit so a future
            # shape change cannot silently fall through to a restore.)
        elif status == "HELD":
            held_before += 1
            if str(entry.get("first_seen_scan") or "") in diagnostic_scan_ids:
                purge.append(
                    {
                        "signal_id": str(entry.get("signal_id") or ""),
                        "first_seen_scan": entry.get("first_seen_scan") or "",
                        "plane": (entry.get("signal") or {}).get("plane") or "",
                        "review_due": bool(entry.get("review_due")),
                    }
                )

    return {
        "restore": restore,
        "purge": purge,
        "mismatches": mismatches,
        "legacy_untouched": legacy_untouched,
        "expired_not_restored": expired_not_restored,
        "held_before": held_before,
    }


def restore_veil(
    *,
    hold_path: str | os.PathLike,
    decisions_path: str | os.PathLike,
    reviewer: str,
    reason: str,
    diagnostic_scan_ids: list,
    dry_run: bool = True,
    explicit_signal_ids: list | None = None,
    fir031_scan_id: str = FIR031_SCAN_ID,
) -> dict:
    """Governed Veil #1 restore: re-hold diagnostic-expired tombstones,
    purge diagnostic-origin holds. Dry-run (default) writes nothing.

    Execute mode fails closed: it aborts with no partial application
    if any entry mismatches the live tombstones, if an explicitly
    named signal is not a matching restore candidate, if a restore
    signal already has an active HELD entry, or if a legacy PROMOTED
    tombstone ever appears in either set. The decision record — with
    the full original tombstone payloads for restored entries and the
    full payloads for purged entries — is written to the ledger BEFORE
    the state file is written.
    """
    if not str(reviewer or "").strip():
        raise ValueError("reviewer is required: a Veil restore is a governed transition, not an anonymous act")
    if not str(reason or "").strip():
        raise ValueError("reason is required: a governed transition must state why")
    diagnostic = {str(s) for s in (diagnostic_scan_ids or [])}
    if not diagnostic:
        raise ValueError("diagnostic_scan_ids is required: the restore selector is defined by the diagnostic scans")
    if not str(fir031_scan_id or "").strip():
        raise ValueError("fir031_scan_id is required: restored entries return to the last FIR-cycle scan")

    hold = load_hold(hold_path)
    classified = _classify_restore(hold, diagnostic)
    restore = classified["restore"]
    purge = classified["purge"]
    mismatches = classified["mismatches"]

    not_found: list[str] = []
    if explicit_signal_ids is not None:
        wanted = {str(s) for s in explicit_signal_ids}
        found = {item["signal_id"] for item in restore}
        not_found = sorted(wanted - found)
        restore = [item for item in restore if item["signal_id"] in wanted]

    for item in restore:
        item["last_processed_scan_restored"] = str(fir031_scan_id)

    counts = {
        "held_before": classified["held_before"],
        "held_after_restore": classified["held_before"] - len(purge) + len(restore),
        "expired_before": sum(
            1
            for entry in hold.values()
            if isinstance(entry, dict) and str(entry.get("status") or "") == "EXPIRED"
        ),
        "expired_after_restore": 0,
        "legacy_promoted_untouched": classified["legacy_untouched"],
        "review_due_held_purged": sum(1 for item in purge if item["review_due"]),
        "expired_not_restored": classified["expired_not_restored"],
    }
    counts["expired_after_restore"] = counts["expired_before"] - len(restore)

    result: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "reviewer": str(reviewer).strip(),
        "reason": str(reason).strip(),
        "diagnostic_scan_ids": sorted(diagnostic),
        "fir031_scan_id": str(fir031_scan_id),
        "ttl": VEIL_MISSED_SCAN_TTL,
        "counts": counts,
        "mismatches": mismatches,
        "explicit_signal_ids_not_found": not_found,
    }
    if dry_run:
        result["would_restore_count"] = len(restore)
        result["would_purge_count"] = len(purge)
        result["would_restore"] = restore
        result["would_purge"] = purge
        return result

    # Execute: fail closed, no partial application.
    if mismatches:
        raise ValueError(
            "restore aborted: live tombstones mismatch the selector: "
            + "; ".join(
                f"{m['signal_id']}: {', '.join(m['problems'])}" for m in mismatches
            )
        )
    if not_found:
        raise ValueError(
            "restore aborted: explicit signal_ids not matching restore candidates: "
            + ", ".join(not_found)
        )
    if not restore and not purge:
        raise ValueError("restore aborted: selector found nothing to restore or purge")
    restore_ids = {item["signal_id"] for item in restore}
    purge_ids = {item["signal_id"] for item in purge}
    if restore_ids & purge_ids:
        raise ValueError(
            "restore aborted: restore/purge overlap: " + ", ".join(sorted(restore_ids & purge_ids))
        )
    active_keys = {
        str(key) for key, entry in hold.items()
        if isinstance(entry, dict) and not str(key).startswith("__terminal__:")
    }
    collisions = sorted(restore_ids & active_keys)
    if collisions:
        raise ValueError(
            "restore aborted: signal already has an active HELD entry: " + ", ".join(collisions)
        )

    timestamp = datetime.datetime.utcnow().isoformat()
    decision_id = str(uuid.uuid4())
    restored_from: list[dict] = []
    purged: list[dict] = []
    new_hold: dict = dict(hold)
    restored: list[dict] = []
    for item in restore:
        original = hold[item["tombstone_key"]]
        restored_from.append(dict(original))
        entry = dict(original)
        entry["status"] = "HELD"
        entry["missed_scans"] = int(item["missed_scans_restored"])
        entry["consecutive_scans"] = 0
        entry["review_due"] = False
        entry["legacy_promotion"] = False
        entry["last_processed_scan"] = str(fir031_scan_id)
        entry["updated_at"] = timestamp
        entry["observations"] = list(item["observations_kept"]) + [
            {
                "scan_id": "",
                "timestamp": timestamp,
                "event": "restored",
                "decision_id": decision_id,
                "diagnostic_scan_ids": sorted(diagnostic),
                "restored_from": item["tombstone_key"],
            }
        ]
        new_hold.pop(item["tombstone_key"], None)
        new_hold[item["signal_id"]] = entry
        restored.append(
            {
                **item,
                "missed_scans_restored": int(item["missed_scans_restored"]),
                "last_processed_scan_restored": str(fir031_scan_id),
            }
        )
    for item in purge:
        key, entry = _find_entry(hold, item["signal_id"])
        if entry is None:
            raise ValueError(
                f"restore aborted: purge entry {item['signal_id']!r} not found in live hold"
            )
        purged.append(dict(entry))
        new_hold.pop(key, None)

    record: dict[str, Any] = {
        "decision_id": decision_id,
        "timestamp": timestamp,
        "decision": "veil_restore",
        "reviewer": str(reviewer).strip(),
        "reason": str(reason).strip(),
        "diagnostic_scan_ids": sorted(diagnostic),
        "fir031_scan_id": str(fir031_scan_id),
        "ttl": VEIL_MISSED_SCAN_TTL,
        "restore_count": len(restored),
        "purge_count": len(purged),
        "restored_signal_ids": [item["signal_id"] for item in restored],
        "purged_signal_ids": [item["signal_id"] for item in purged],
        # Full payloads, so the repair is reversible from the ledger
        # alone: restored entries from their original tombstones, purged
        # entries as they stood in the active hold.
        "restored_from": restored_from,
        "purged": purged,
        "counts": counts,
    }

    # Ledger BEFORE state, mirroring decide(): a state change never
    # exists without its record.
    decisions = load_decisions(decisions_path)
    decisions.append(record)
    save_decisions(decisions, decisions_path)
    save_hold(new_hold, hold_path)

    result["dry_run"] = False
    result["decision_id"] = decision_id
    result["restore_count"] = len(restored)
    result["purge_count"] = len(purged)
    result["restored"] = restored
    result["purged"] = purged
    return result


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

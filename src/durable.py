"""Durable archive backend for Vara MCP on serverless (Defect B).

Local /tmp is a hot cache only — on Vercel it dies with the instance, which
is how the inaugural scan's server-side record evaporated on 2026-10-06.
This module dual-writes scan reports and key state files (scan archive AND
Veil hold state) to a durable store so results survive instance recycling.

Backends (``VARA_DURABLE_BACKEND``):

  blob    Vercel Blob (preferred; smallest change from the path-based code —
          scan JSON and veil JSON stored as blobs). Requires
          ``BLOB_READ_WRITE_TOKEN`` in the Vercel project environment.
  github  Legacy backend: GitHub contents API on an archive branch.
          Requires ``GITHUB_TOKEN`` (contents:write).
  local   Filesystem archive under ``VARA_LOCAL_ARCHIVE_ROOT`` (default
          ``<data root>/durable_archive``). Used automatically for
          non-serverless runs with no durable credentials configured, so
          local development and tests exercise the full durable interface
          without Blob/GitHub credentials. NOT durable on Vercel.
  none    No durable store. On serverless (VERCEL set) with no credentials
          configured this is the honest default: ``enabled()`` is False and
          callers report that records will not survive instance recycling.

Selection when ``VARA_DURABLE_BACKEND`` is unset: blob if a Blob token is
present, else github if a GitHub token is present, else local off-serverless
/ none on serverless.

Upstream error bodies are never logged (Defect A rule 5) — failures log a
status code or exception class only.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from . import config

logger = logging.getLogger(__name__)

_GITHUB_API = "https://api.github.com"
_BLOB_API = "https://blob.vercel-storage.com"
_ARCHIVE_PREFIX = "data/archive"


def _on_serverless() -> bool:
    return bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))


def _blob_token() -> str:
    return (os.environ.get("BLOB_READ_WRITE_TOKEN") or "").strip()


def _github_token() -> str:
    return (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()


def _backend() -> str:
    explicit = (os.environ.get("VARA_DURABLE_BACKEND") or "").strip().lower()
    if explicit in ("blob", "github", "local", "filesystem", "none"):
        return "local" if explicit == "filesystem" else explicit
    if explicit:
        return "none"
    if _blob_token():
        return "blob"
    if _github_token():
        return "github"
    return "none" if _on_serverless() else "local"


def backend_name() -> str:
    return _backend()


def enabled() -> bool:
    backend = _backend()
    if backend == "blob":
        return bool(_blob_token())
    if backend == "github":
        return bool(_github_token())
    if backend == "local":
        return True
    return False


def _local_root() -> Path:
    explicit = os.environ.get("VARA_LOCAL_ARCHIVE_ROOT")
    if explicit:
        return Path(explicit)
    return config.VARA_DATA_ROOT / "durable_archive"


def _http_request(method, url, *, headers=None, params=None, json_body=None, content=None, timeout=60.0):
    try:
        import httpx
        r = httpx.request(method, url, headers=headers or {}, params=params,
                          json=json_body, content=content, timeout=timeout)
        return r.status_code, r.content
    except ImportError:
        pass
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    data = content
    hdrs = dict(headers or {})
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _repo() -> str:
    return (os.environ.get("VARA_GITHUB_REPO") or "kushkillerjsixx66/vara-mcp-server").strip()


def _branch() -> str:
    return (os.environ.get("VARA_GITHUB_BRANCH") or "vara-archive").strip()


def _github_headers() -> dict:
    return {
        "Authorization": f"Bearer {_github_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _contents_url(path: str) -> str:
    return f"{_GITHUB_API}/repos/{_repo()}/contents/{path}"


def _github_get_file(path: str):
    try:
        status, body = _http_request("GET", _contents_url(path), headers=_github_headers(),
                                     params={"ref": _branch()}, timeout=30.0)
        if status == 404:
            return None
        if status != 200:
            logger.warning("durable github get %s -> status %s", path, status)
            return None
        return json.loads(body.decode("utf-8"))
    except Exception as e:
        logger.warning("durable github get %s failed: %s", path, type(e).__name__)
        return None


def _github_put_file(path: str, content: str, message: str) -> bool:
    existing = _github_get_file(path)
    payload: dict = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": _branch(),
    }
    if existing and existing.get("sha"):
        payload["sha"] = existing["sha"]
    try:
        status, _ = _http_request("PUT", _contents_url(path), headers=_github_headers(),
                                  json_body=payload, timeout=60.0)
        if status == 409:
            existing = _github_get_file(path)
            if existing and existing.get("sha"):
                payload["sha"] = existing["sha"]
                status, _ = _http_request("PUT", _contents_url(path), headers=_github_headers(),
                                          json_body=payload, timeout=60.0)
        if status not in (200, 201):
            logger.warning("durable github put %s -> status %s", path, status)
            return False
        return True
    except Exception as e:
        logger.warning("durable github put %s failed: %s", path, type(e).__name__)
        return False


def _github_get_text(path: str):
    payload = _github_get_file(path)
    if not payload:
        return None
    raw = payload.get("content") or ""
    try:
        return base64.b64decode("".join(raw.split())).decode("utf-8")
    except Exception:
        return None


def _blob_headers() -> dict:
    return {"Authorization": f"Bearer {_blob_token()}"}


def _blob_put_text(path: str, content: str) -> bool:
    headers = {
        **_blob_headers(),
        "x-add-random-suffix": "0",
        "x-allow-overwrite": "1",
        "Content-Type": "application/json",
    }
    # Private by default (audit 2026-11-27, finding M7): scan reports are
    # the product's evidence archive and blob pathnames are deterministic,
    # so an unset access mode must not leave the archive world-readable at
    # predictable URLs. Public requires an explicit operator choice via
    # VARA_BLOB_ACCESS=public.
    access = (os.environ.get("VARA_BLOB_ACCESS") or "private").strip().lower()
    if access in ("public", "private"):
        headers["x-vercel-blob-access"] = access
    try:
        status, _ = _http_request("PUT", f"{_BLOB_API}/{path}", headers=headers,
                                  content=content.encode("utf-8"), timeout=60.0)
        if status not in (200, 201):
            logger.warning("durable blob put %s -> status %s", path, status)
            return False
        return True
    except Exception as e:
        logger.warning("durable blob put %s failed: %s", path, type(e).__name__)
        return False


def _blob_get_text(path: str):
    try:
        status, body = _http_request("GET", _BLOB_API + "/", headers=_blob_headers(),
                                     params={"prefix": path, "limit": "100"}, timeout=30.0)
        if status != 200:
            logger.warning("durable blob list %s -> status %s", path, status)
            return None
        listing = json.loads(body.decode("utf-8"))
        match = None
        for blob in listing.get("blobs") or []:
            if blob.get("pathname") == path:
                match = blob
                break
        if not match:
            return None
        download = match.get("downloadUrl") or match.get("url")
        if not download:
            return None
        status, body = _http_request("GET", download, headers=_blob_headers(), timeout=30.0)
        if status != 200:
            logger.warning("durable blob get %s -> status %s", path, status)
            return None
        return body.decode("utf-8")
    except Exception as e:
        logger.warning("durable blob get %s failed: %s", path, type(e).__name__)
        return None



def _blob_get_text_with_etag(path: str) -> tuple[Optional[str], Optional[str]]:
    """Read a Blob state object and the ETag for the exact version read.

    State objects are private so cache=0 can bypass the CDN and keep the
    downloaded body paired with the origin ETag returned by the list API.
    """
    status, body = _http_request(
        "GET", _BLOB_API + "/", headers=_blob_headers(),
        params={"prefix": path, "limit": "100"}, timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(f"blob list status {status}")
    listing = json.loads(body.decode("utf-8"))
    match = next(
        (blob for blob in listing.get("blobs") or []
         if blob.get("pathname") == path),
        None,
    )
    if not match:
        return None, None
    etag = match.get("etag")
    download = match.get("downloadUrl") or match.get("url")
    if not etag or not download:
        raise RuntimeError("blob metadata missing ETag or download URL")

    # The SDK's useCache=False behavior is cache=0 for private blobs.
    parts = urllib.parse.urlsplit(download)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query.append(("cache", "0"))
    fresh_url = urllib.parse.urlunsplit((
        parts.scheme, parts.netloc, parts.path,
        urllib.parse.urlencode(query), parts.fragment,
    ))
    status, body = _http_request(
        "GET", fresh_url, headers=_blob_headers(), timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(f"blob download status {status}")
    return body.decode("utf-8"), str(etag)


def _blob_put_text_conditional(
    path: str, content: str, etag: Optional[str],
) -> int:
    """Write a private Blob only if the version read by this writer is current.

    An absent ETag means create-only: x-allow-overwrite=0 makes concurrent
    first writers race safely, with the loser re-reading and merging.
    """
    headers = {
        **_blob_headers(),
        "x-add-random-suffix": "0",
        "x-vercel-blob-access": "private",
        "Content-Type": "application/json",
    }
    if etag:
        headers["x-allow-overwrite"] = "1"
        headers["x-if-match"] = etag
    else:
        headers["x-allow-overwrite"] = "0"
    status, _ = _http_request(
        "PUT", f"{_BLOB_API}/{path}", headers=headers,
        content=content.encode("utf-8"), timeout=60.0,
    )
    return status


def _blob_merge_put_state(
    name: str, local_text: str, retries: int = 4,
) -> tuple[bool, str]:
    """Merge and conditionally persist one state file with bounded retries."""
    path = _state_path(name)
    access = (os.environ.get("VARA_BLOB_ACCESS") or "private").strip().lower()
    if access != "private":
        # Public Blob stores are CDN-served and cannot provide the uncached
        # origin read needed to pair the body with the current ETag safely.
        return False, "requires_private_blob_store"
    for _ in range(retries):
        try:
            remote_text, etag = _blob_get_text_with_etag(path)
            merged = _merge_state_text(name, local_text, remote_text)
            result = _blob_put_text_conditional(path, merged, etag)
        except Exception as e:
            logger.warning(
                "durable blob state reconcile %s failed: %s",
                name, type(e).__name__,
            )
            return False, "failed"
        if result in (200, 201):
            return True, "ok"
        if result in (409, 412):
            # Another writer won. Re-read its committed version, merge again,
            # and retry against that version's ETag.
            continue
        logger.warning(
            "durable blob state put %s -> status %s", name, result,
        )
        return False, "failed"
    logger.warning(
        "durable blob state put %s exhausted %s conditional retries",
        name, retries,
    )
    return False, "conflict_retry_exhausted"

def _local_put_text(path: str, content: str) -> bool:
    try:
        dest = _local_root() / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        return True
    except OSError as e:
        logger.warning("durable local put %s failed: %s", path, type(e).__name__)
        return False


def _local_get_text(path: str):
    try:
        src = _local_root() / path
        if not src.is_file():
            return None
        return src.read_text(encoding="utf-8")
    except OSError:
        return None


def _store_put_text(path: str, content: str, message: str = "") -> bool:
    backend = _backend()
    if backend == "blob":
        return _blob_put_text(path, content)
    if backend == "github":
        return _github_put_file(path, content, message or f"archive: {path}")
    if backend == "local":
        return _local_put_text(path, content)
    return False


def _store_get_text(path: str):
    backend = _backend()
    if backend == "blob":
        return _blob_get_text(path)
    if backend == "github":
        return _github_get_text(path)
    if backend == "local":
        return _local_get_text(path)
    return None


def _scan_path(filename: str) -> str:
    return f"{_ARCHIVE_PREFIX}/scans/{filename}"


def _index_path() -> str:
    return f"{_ARCHIVE_PREFIX}/index.json"


def _state_path(name: str) -> str:
    return f"{_ARCHIVE_PREFIX}/state/{name}"


def load_index() -> list:
    if not enabled():
        return []
    text = _store_get_text(_index_path())
    if not text:
        return []
    try:
        data = json.loads(text)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _merge_index_entries(local: list, remote: list) -> list:
    """Merge scan-index entries with local entries winning duplicate scan IDs."""
    merged: list = []
    positions: dict[str, int] = {}
    seen_unkeyed: list = []
    for entry in local + remote:
        if not isinstance(entry, dict):
            if entry not in seen_unkeyed:
                seen_unkeyed.append(entry)
                merged.append(entry)
            continue
        scan_id = entry.get("scan_id")
        if scan_id is None:
            if entry not in seen_unkeyed:
                seen_unkeyed.append(entry)
                merged.append(entry)
            continue
        key = str(scan_id)
        if key in positions:
            # Local entries are traversed first and must remain authoritative.
            continue
        positions[key] = len(merged)
        merged.append(entry)
    return merged[:500]


def _blob_merge_put_index(entries: list, retries: int = 4) -> bool:
    """Persist the scan index with per-object ETag compare-and-swap."""
    access = (os.environ.get("VARA_BLOB_ACCESS") or "private").strip().lower()
    if access != "private":
        logger.warning("durable Blob index CAS requires a private Blob store")
        return False
    path = _index_path()
    for _ in range(retries):
        try:
            remote_text, etag = _blob_get_text_with_etag(path)
            remote: list = []
            if remote_text:
                parsed = json.loads(remote_text)
                if isinstance(parsed, list):
                    remote = parsed
            merged = _merge_index_entries(entries, remote)
            body = json.dumps(merged, indent=2, default=str)
            result = _blob_put_text_conditional(path, body, etag)
        except Exception as e:
            logger.warning(
                "durable blob index reconcile failed: %s", type(e).__name__,
            )
            return False
        if result in (200, 201):
            return True
        if result in (409, 412):
            continue
        logger.warning("durable blob index put -> status %s", result)
        return False
    logger.warning("durable blob index put exhausted %s conditional retries", retries)
    return False


def save_index(entries: list) -> bool:
    if not enabled():
        return False
    if _backend() == "blob":
        return _blob_merge_put_index(entries)
    body = json.dumps(entries, indent=2, default=str)
    return _store_put_text(_index_path(), body, "chore(archive): update scan index")


def persist_scan_report(report: dict, local_path: Optional[Path] = None) -> dict:
    status: dict = {"backend": _backend(), "persisted": False}
    if not enabled():
        status["reason"] = ("durable backend not configured "
                            "(set BLOB_READ_WRITE_TOKEN for Vercel Blob, or GITHUB_TOKEN)")
        return status
    scan_id = str(report.get("scan_id") or "unknown")
    short = scan_id.replace("-", "")[:8]
    filename = f"scan_{short}.json"
    if local_path and local_path.name.startswith("scan_"):
        filename = local_path.name
    body = json.dumps(report, indent=2, default=str)
    ok = _store_put_text(_scan_path(filename), body,
                         f"archive: scan {short} ({report.get('scan_label') or ''})".strip())
    status["scan_file"] = filename
    status["pathname"] = _scan_path(filename)
    if _backend() == "github":
        status["branch"] = _branch()
        status["repo"] = _repo()
    if _backend() == "local":
        status["archive_root"] = str(_local_root())
    if not ok:
        status["reason"] = "failed to write scan file"
        return status
    meta = {
        "scan_id": report.get("scan_id"),
        "scan_label": report.get("scan_label"),
        "timestamp": report.get("timestamp"),
        "config_hash": report.get("config_hash"),
        "active_planes": report.get("active_planes"),
        "signal_count": len(report.get("signals") or []),
        "all_signal_count": len(report.get("all_signals") or report.get("signals") or []),
        "null_result": report.get("null_result"),
        "file": filename,
    }
    index = [e for e in load_index() if e.get("scan_id") != meta["scan_id"]]
    index.insert(0, meta)
    index = index[:500]
    index_ok = save_index(index)
    # Non-Blob backends retain the historical verify-and-repair fallback.
    # Blob writes now use per-object ETag CAS in save_index(), so concurrent
    # index updates are re-read, re-merged, and retried before this point.
    if index_ok:
        current = load_index()
        if not any(e.get("scan_id") == meta["scan_id"] for e in current):
            merged = [e for e in current if e.get("scan_id") != meta["scan_id"]]
            merged.insert(0, meta)
            index_ok = save_index(merged[:500])
    status["persisted"] = True
    status["index_updated"] = index_ok
    return status


def _merge_veil_hold(local: dict, remote: dict) -> dict:
    """Merge Veil lifecycle state without resurrecting terminal lifecycles.

    Active and terminal records carry a lifecycle_id. A terminal tombstone
    suppresses only the stale active copy of that same lifecycle; a later
    recurrence has a new lifecycle_id and remains eligible. Observation
    events are unioned by (scan_id, event), making repeated reconciliation
    idempotent.
    """
    terminal_identities = {
        (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        for key, entry in list(remote.items()) + list(local.items())
        if isinstance(entry, dict) and (
            str(key).startswith("__terminal__:") or
            entry.get("status") in {"PROMOTED", "EXPIRED"}
        )
    }
    merged: dict = {}
    for key, candidate in list(remote.items()) + list(local.items()):
        if not isinstance(candidate, dict) or not candidate.get("signal_id"):
            continue
        entry = dict(candidate)
        lifecycle = str(entry.get("lifecycle_id") or
                        f"legacy:{entry.get('first_seen_scan', '')}")
        entry["lifecycle_id"] = lifecycle
        current = merged.get(key)
        if current is None:
            merged[key] = entry
            continue
        current_lifecycle = str(current.get("lifecycle_id") or
                                f"legacy:{current.get('first_seen_scan', '')}")
        current_identity = (str(current.get("signal_id") or ""), current_lifecycle)
        candidate_identity = (str(entry.get("signal_id") or ""), lifecycle)
        if current_identity != candidate_identity:
            # A tombstone suppresses only the same signal's same lifecycle,
            # regardless of clock skew on the two instances.
            if current_identity in terminal_identities and candidate_identity not in terminal_identities:
                merged[key] = entry
            elif candidate_identity in terminal_identities and current_identity not in terminal_identities:
                pass
            else:
                current_rank = (str(current.get("updated_at") or current.get("last_seen_scan") or ""),
                                len(current.get("observations") or []))
                candidate_rank = (str(entry.get("updated_at") or entry.get("last_seen_scan") or ""),
                                  len(entry.get("observations") or []))
                if candidate_rank > current_rank:
                    merged[key] = entry
            continue

        events = {}
        for event in (current.get("observations") or []) + (entry.get("observations") or []):
            if not isinstance(event, dict):
                continue
            event_key = (str(event.get("scan_id") or ""), str(event.get("event") or ""))
            previous = events.get(event_key)
            if previous is None or str(event.get("timestamp") or "") > str(previous.get("timestamp") or ""):
                events[event_key] = dict(event)
        observations = sorted(events.values(), key=lambda item: (
            str(item.get("timestamp") or ""), str(item.get("scan_id") or ""),
            str(item.get("event") or "")
        ))
        chosen = dict(current)
        rank_current = (str(current.get("updated_at") or current.get("last_seen_scan") or ""),
                        len(current.get("observations") or []))
        rank_entry = (str(entry.get("updated_at") or entry.get("last_seen_scan") or ""),
                      len(entry.get("observations") or []))
        if rank_entry > rank_current:
            chosen.update(entry)
        chosen["observations"] = observations
        chosen["updated_at"] = max(
            str(current.get("updated_at") or ""), str(entry.get("updated_at") or "")
        )
        statuses = {str(current.get("status") or "HELD"), str(entry.get("status") or "HELD")}
        terminal = statuses.intersection({"PROMOTED", "EXPIRED"})
        if terminal:
            # A terminal transition cannot be overwritten by a stale HELD copy.
            chosen["status"] = "PROMOTED" if "PROMOTED" in terminal else "EXPIRED"
        observed_recurrence = len({
            str(event.get("scan_id")) for event in observations
            if event.get("event") in {"held", "sighting"} and event.get("scan_id")
        })
        chosen["recurrence_count"] = max(
            observed_recurrence,
            int(current.get("recurrence_count") or 0),
            int(entry.get("recurrence_count") or 0),
        )
        trailing = 0
        for event in reversed(observations):
            if event.get("event") not in {"held", "sighting"}:
                break
            trailing += 1
        if any(event.get("event") == "missed" for event in observations):
            chosen["consecutive_scans"] = trailing
        else:
            chosen["consecutive_scans"] = max(
                trailing,
                int(current.get("consecutive_scans") or 0),
                int(entry.get("consecutive_scans") or 0),
            )
        if observations:
            sightings = [event for event in observations
                         if event.get("event") in {"held", "sighting"}]
            if sightings:
                latest = sightings[-1]
                chosen["last_seen_scan"] = latest.get("scan_id", chosen.get("last_seen_scan"))
            trailing_missed = 0
            for event in reversed(observations):
                if event.get("event") != "missed":
                    break
                trailing_missed += 1
            if any(event.get("event") == "missed" for event in observations):
                chosen["missed_scans"] = trailing_missed
            else:
                # Preserve counters from pre-tombstone legacy records that
                # did not retain per-scan missed observations.
                chosen["missed_scans"] = max(
                    int(current.get("missed_scans") or 0),
                    int(entry.get("missed_scans") or 0),
                )
        merged[key] = chosen

    # Normalize any terminal record still using its legacy active key.
    for key, entry in list(merged.items()):
        if entry.get("status") in {"PROMOTED", "EXPIRED"} and not key.startswith("__terminal__:"):
            signal_id = str(entry.get("signal_id") or key)
            lifecycle = str(entry.get("lifecycle_id") or
                            f"legacy:{entry.get('first_seen_scan', '')}")
            terminal_key = f"__terminal__:{signal_id}:{lifecycle}"
            merged.pop(key, None)
            merged[terminal_key] = entry

    terminal_identities = {
        (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        for key, entry in merged.items()
        if key.startswith("__terminal__:") or entry.get("status") in {"PROMOTED", "EXPIRED"}
    }
    for key, entry in list(merged.items()):
        identity = (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        if not key.startswith("__terminal__:") and identity in terminal_identities:
            merged.pop(key, None)
    return merged


def _merge_state_text(name: str, local_text: str, remote_text: Optional[str] = None) -> str:
    """Union-merge local state with the durable copy before persisting.

    Audit 2026-11-27, finding M6: persist_state_files used to overwrite the
    durable copy with local state unconditionally, so on a multi-instance
    deployment the last writer silently erased other instances' Veil/Vault
    updates. The merge preserves durable-only entries and lets local win
    per identity (the local copy holds this instance's newest writes):

    - Veil hold state: lifecycle-aware event union; terminal tombstones
      suppress stale copies of the same lifecycle, while a new lifecycle
      remains eligible. Trajectory dictionaries retain the key-union merge.
    - list-shaped state (vault_signals by vault_id, drift log by
      scan/source/plane): identity union, local wins per identity;
      entries without a recognizable identity are kept unless an identical
      entry is already present.
    - anything unparseable or shape-mismatched: local wins outright
      (the pre-fix behavior), so a corrupt durable copy never blocks a
      persist.
    """
    if remote_text is None:
        remote_text = _store_get_text(_state_path(name))
    if not remote_text:
        return local_text
    try:
        local = json.loads(local_text)
        remote = json.loads(remote_text)
    except Exception:
        return local_text
    if isinstance(local, dict) and isinstance(remote, dict):
        if name == "veil_hold.json":
            merged = _merge_veil_hold(local, remote)
        else:
            merged = dict(remote)
            merged.update(local)
        return json.dumps(merged, indent=2, default=str)
    if isinstance(local, list) and isinstance(remote, list):
        def _identity(item):
            if not isinstance(item, dict):
                return None
            if item.get("vault_id"):
                return ("vault_id", item["vault_id"])
            if item.get("scan_id") and item.get("source_id"):
                return ("drift", item["scan_id"], item["source_id"], item.get("plane"))
            if item.get("signal_id"):
                return ("signal_id", item["signal_id"])
            return None

        merged_by_id: dict = {}
        order: list = []
        for item in remote + local:
            ident = _identity(item)
            if ident is None:
                if item not in order:
                    order.append(item)
                continue
            if ident not in merged_by_id:
                order.append(ident)
            merged_by_id[ident] = item  # local comes last: local wins
        out = [merged_by_id[o] if isinstance(o, tuple) else o for o in order]
        return json.dumps(out, indent=2, default=str)
    return local_text


def persist_state_files() -> dict:
    status: dict = {"backend": _backend(), "files": {}}
    if not enabled():
        status["reason"] = "durable backend not configured"
        return status
    mapping = {
        "vault_signals.json": config.VAULT_SIGNALS_PATH,
        "veil_hold.json": config.VEIL_HOLD_PATH,
        "veil_trajectories.json": config.VEIL_TRAJECTORIES_PATH,
        "vara_drift_log.json": config.DRIFT_LOG_PATH,
    }
    for name, path in mapping.items():
        if not path.is_file():
            status["files"][name] = "missing_local"
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            status["files"][name] = f"read_error:{type(e).__name__}"
            continue
        if _backend() == "blob":
            ok, outcome = _blob_merge_put_state(name, text)
            status["files"][name] = outcome
            continue

        text = _merge_state_text(name, text)
        ok = _store_put_text(_state_path(name), text, f"archive: state {name}")
        if ok and name == "veil_hold.json":
            # Non-Blob backends retain the existing best-effort repair.
            # GitHub/local backends do not expose this adapter's ETag CAS path.
            remote_after = _store_get_text(_state_path(name))
            if remote_after:
                try:
                    reconciled = _merge_veil_hold(
                        json.loads(text), json.loads(remote_after)
                    )
                    repaired = json.dumps(reconciled, indent=2, default=str)
                    if repaired != remote_after:
                        ok = _store_put_text(
                            _state_path(name), repaired,
                            "archive: reconcile Veil lifecycle state"
                        )
                except Exception:
                    ok = False
        status["files"][name] = "ok" if ok else "failed"
    return status


def hydrate_from_durable() -> dict:
    result: dict = {"backend": _backend(), "hydrated_scans": 0, "hydrated_state": 0}
    if not enabled():
        return result
    # Durable state BEFORE package seeding (audit 2026-11-27): the seeding
    # step inside ensure_writable_data_root() fills missing state files
    # from the package tree, so seeding first shadows the durable copies —
    # a fresh data root would boot from the stale package seed instead of
    # the archive. Fetch durable state first; seeding then fills only
    # what the archive does not have. (Previously invisible because the
    # default package path pointed at /var/task, which exists only on
    # Vercel; the repo-relative fallback made the shadowing real.)
    config.VARA_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("vault_signals.json", "veil_hold.json", "veil_trajectories.json", "vara_drift_log.json"):
        dest = config.VARA_DATA_ROOT / name
        remote_text = _store_get_text(_state_path(name))
        if remote_text is None:
            continue
        try:
            if dest.exists():
                # Reconcile every durable state file into an existing warm
                # instance, not only Veil. Otherwise read-only requests can
                # observe stale Vault-signal, trajectory, or drift state
                # until that instance happens to perform a later write.
                local_text = dest.read_text(encoding="utf-8")
                try:
                    reconciled = _merge_state_text(name, local_text, remote_text)
                    if reconciled != local_text:
                        dest.write_text(reconciled, encoding="utf-8")
                        result["hydrated_state"] += 1
                except Exception:
                    # Preserve the local hot cache if either side is malformed.
                    pass
                continue
            dest.write_text(remote_text, encoding="utf-8")
            result["hydrated_state"] += 1
        except OSError:
            pass
    config.ensure_writable_data_root()
    for entry in load_index():
        filename = entry.get("file") or ""
        if not filename:
            continue
        dest = config.OUTPUT_DIR / filename
        if dest.exists():
            continue
        text = _store_get_text(_scan_path(filename))
        if text is None:
            continue
        try:
            dest.write_text(text, encoding="utf-8")
            result["hydrated_scans"] += 1
        except OSError:
            pass
    return result


def _budget_path() -> str:
    return _state_path("scan_budget.json")


def load_budget_state() -> Optional[dict]:
    """Read the scan-budget counters from the durable store, if any."""
    if not enabled():
        return None
    text = _store_get_text(_budget_path())
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_budget_state(state: dict) -> bool:
    if not enabled():
        return False
    body = json.dumps(state, indent=2, default=str)
    return _store_put_text(_budget_path(), body, "chore(archive): scan budget counters")


def list_durable_scans(limit: int = 20) -> list:
    return load_index()[:limit]


def fetch_durable_scan(scan_id: str):
    if not enabled() or not scan_id:
        return None
    sid = scan_id.strip()
    for entry in load_index():
        eid = str(entry.get("scan_id") or "")
        fname = str(entry.get("file") or "")
        if eid == sid or eid.startswith(sid) or fname.startswith(f"scan_{sid[:8]}"):
            text = _store_get_text(_scan_path(fname))
            if text is None:
                continue
            try:
                return json.loads(text)
            except Exception:
                return None
    short = sid.replace("-", "")[:8]
    text = _store_get_text(_scan_path(f"scan_{short}.json"))
    if text is not None:
        try:
            return json.loads(text)
        except Exception:
            return None
    return None
    if not enabled():
        return False
    body = json.dumps(entries, indent=2, default=str)
    return _store_put_text(_index_path(), body, "chore(archive): update scan index")


def persist_scan_report(report: dict, local_path: Optional[Path] = None) -> dict:
    status: dict = {"backend": _backend(), "persisted": False}
    if not enabled():
        status["reason"] = ("durable backend not configured "
                            "(set BLOB_READ_WRITE_TOKEN for Vercel Blob, or GITHUB_TOKEN)")
        return status
    scan_id = str(report.get("scan_id") or "unknown")
    short = scan_id.replace("-", "")[:8]
    filename = f"scan_{short}.json"
    if local_path and local_path.name.startswith("scan_"):
        filename = local_path.name
    body = json.dumps(report, indent=2, default=str)
    ok = _store_put_text(_scan_path(filename), body,
                         f"archive: scan {short} ({report.get('scan_label') or ''})".strip())
    status["scan_file"] = filename
    status["pathname"] = _scan_path(filename)
    if _backend() == "github":
        status["branch"] = _branch()
        status["repo"] = _repo()
    if _backend() == "local":
        status["archive_root"] = str(_local_root())
    if not ok:
        status["reason"] = "failed to write scan file"
        return status
    meta = {
        "scan_id": report.get("scan_id"),
        "scan_label": report.get("scan_label"),
        "timestamp": report.get("timestamp"),
        "config_hash": report.get("config_hash"),
        "active_planes": report.get("active_planes"),
        "signal_count": len(report.get("signals") or []),
        "all_signal_count": len(report.get("all_signals") or report.get("signals") or []),
        "null_result": report.get("null_result"),
        "file": filename,
    }
    index = [e for e in load_index() if e.get("scan_id") != meta["scan_id"]]
    index.insert(0, meta)
    index = index[:500]
    index_ok = save_index(index)
    # Verify-and-repair (audit 2026-11-27, finding M6): the index update is
    # a read-modify-write against a shared store with no locking, so a
    # concurrent instance's save can clobber this entry between our read
    # and our write. Re-read once; if our scan_id was clobbered, re-merge
    # it into the winner's index and save again. Bounded to one repair —
    # beyond that, the scan file itself is durable and only its index
    # entry is at risk.
    if index_ok:
        current = load_index()
        if not any(e.get("scan_id") == meta["scan_id"] for e in current):
            merged = [e for e in current if e.get("scan_id") != meta["scan_id"]]
            merged.insert(0, meta)
            index_ok = save_index(merged[:500])
    status["persisted"] = True
    status["index_updated"] = index_ok
    return status


def _merge_veil_hold(local: dict, remote: dict) -> dict:
    """Merge Veil lifecycle state without resurrecting terminal lifecycles.

    Active and terminal records carry a lifecycle_id. A terminal tombstone
    suppresses only the stale active copy of that same lifecycle; a later
    recurrence has a new lifecycle_id and remains eligible. Observation
    events are unioned by (scan_id, event), making repeated reconciliation
    idempotent.
    """
    terminal_identities = {
        (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        for key, entry in list(remote.items()) + list(local.items())
        if isinstance(entry, dict) and (
            str(key).startswith("__terminal__:") or
            entry.get("status") in {"PROMOTED", "EXPIRED"}
        )
    }
    merged: dict = {}
    for key, candidate in list(remote.items()) + list(local.items()):
        if not isinstance(candidate, dict) or not candidate.get("signal_id"):
            continue
        entry = dict(candidate)
        lifecycle = str(entry.get("lifecycle_id") or
                        f"legacy:{entry.get('first_seen_scan', '')}")
        entry["lifecycle_id"] = lifecycle
        current = merged.get(key)
        if current is None:
            merged[key] = entry
            continue
        current_lifecycle = str(current.get("lifecycle_id") or
                                f"legacy:{current.get('first_seen_scan', '')}")
        current_identity = (str(current.get("signal_id") or ""), current_lifecycle)
        candidate_identity = (str(entry.get("signal_id") or ""), lifecycle)
        if current_identity != candidate_identity:
            # A tombstone suppresses only the same signal's same lifecycle,
            # regardless of clock skew on the two instances.
            if current_identity in terminal_identities and candidate_identity not in terminal_identities:
                merged[key] = entry
            elif candidate_identity in terminal_identities and current_identity not in terminal_identities:
                pass
            else:
                current_rank = (str(current.get("updated_at") or current.get("last_seen_scan") or ""),
                                len(current.get("observations") or []))
                candidate_rank = (str(entry.get("updated_at") or entry.get("last_seen_scan") or ""),
                                  len(entry.get("observations") or []))
                if candidate_rank > current_rank:
                    merged[key] = entry
            continue

        events = {}
        for event in (current.get("observations") or []) + (entry.get("observations") or []):
            if not isinstance(event, dict):
                continue
            event_key = (str(event.get("scan_id") or ""), str(event.get("event") or ""))
            previous = events.get(event_key)
            if previous is None or str(event.get("timestamp") or "") > str(previous.get("timestamp") or ""):
                events[event_key] = dict(event)
        observations = sorted(events.values(), key=lambda item: (
            str(item.get("timestamp") or ""), str(item.get("scan_id") or ""),
            str(item.get("event") or "")
        ))
        chosen = dict(current)
        rank_current = (str(current.get("updated_at") or current.get("last_seen_scan") or ""),
                        len(current.get("observations") or []))
        rank_entry = (str(entry.get("updated_at") or entry.get("last_seen_scan") or ""),
                      len(entry.get("observations") or []))
        if rank_entry > rank_current:
            chosen.update(entry)
        chosen["observations"] = observations
        chosen["updated_at"] = max(
            str(current.get("updated_at") or ""), str(entry.get("updated_at") or "")
        )
        statuses = {str(current.get("status") or "HELD"), str(entry.get("status") or "HELD")}
        terminal = statuses.intersection({"PROMOTED", "EXPIRED"})
        if terminal:
            # A terminal transition cannot be overwritten by a stale HELD copy.
            chosen["status"] = "PROMOTED" if "PROMOTED" in terminal else "EXPIRED"
        observed_recurrence = len({
            str(event.get("scan_id")) for event in observations
            if event.get("event") in {"held", "sighting"} and event.get("scan_id")
        })
        chosen["recurrence_count"] = max(
            observed_recurrence,
            int(current.get("recurrence_count") or 0),
            int(entry.get("recurrence_count") or 0),
        )
        trailing = 0
        for event in reversed(observations):
            if event.get("event") not in {"held", "sighting"}:
                break
            trailing += 1
        if any(event.get("event") == "missed" for event in observations):
            chosen["consecutive_scans"] = trailing
        else:
            chosen["consecutive_scans"] = max(
                trailing,
                int(current.get("consecutive_scans") or 0),
                int(entry.get("consecutive_scans") or 0),
            )
        if observations:
            sightings = [event for event in observations
                         if event.get("event") in {"held", "sighting"}]
            if sightings:
                latest = sightings[-1]
                chosen["last_seen_scan"] = latest.get("scan_id", chosen.get("last_seen_scan"))
            trailing_missed = 0
            for event in reversed(observations):
                if event.get("event") != "missed":
                    break
                trailing_missed += 1
            if any(event.get("event") == "missed" for event in observations):
                chosen["missed_scans"] = trailing_missed
            else:
                # Preserve counters from pre-tombstone legacy records that
                # did not retain per-scan missed observations.
                chosen["missed_scans"] = max(
                    int(current.get("missed_scans") or 0),
                    int(entry.get("missed_scans") or 0),
                )
        merged[key] = chosen

    # Normalize any terminal record still using its legacy active key.
    for key, entry in list(merged.items()):
        if entry.get("status") in {"PROMOTED", "EXPIRED"} and not key.startswith("__terminal__:"):
            signal_id = str(entry.get("signal_id") or key)
            lifecycle = str(entry.get("lifecycle_id") or
                            f"legacy:{entry.get('first_seen_scan', '')}")
            terminal_key = f"__terminal__:{signal_id}:{lifecycle}"
            merged.pop(key, None)
            merged[terminal_key] = entry

    terminal_identities = {
        (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        for key, entry in merged.items()
        if key.startswith("__terminal__:") or entry.get("status") in {"PROMOTED", "EXPIRED"}
    }
    for key, entry in list(merged.items()):
        identity = (
            str(entry.get("signal_id") or ""),
            str(entry.get("lifecycle_id") or f"legacy:{entry.get('first_seen_scan', '')}"),
        )
        if not key.startswith("__terminal__:") and identity in terminal_identities:
            merged.pop(key, None)
    return merged


def _merge_state_text(name: str, local_text: str, remote_text: Optional[str] = None) -> str:
    """Union-merge local state with the durable copy before persisting.

    Audit 2026-11-27, finding M6: persist_state_files used to overwrite the
    durable copy with local state unconditionally, so on a multi-instance
    deployment the last writer silently erased other instances' Veil/Vault
    updates. The merge preserves durable-only entries and lets local win
    per identity (the local copy holds this instance's newest writes):

    - Veil hold state: lifecycle-aware event union; terminal tombstones
      suppress stale copies of the same lifecycle, while a new lifecycle
      remains eligible. Trajectory dictionaries retain the key-union merge.
    - list-shaped state (vault_signals by vault_id, drift log by
      scan/source/plane): identity union, local wins per identity;
      entries without a recognizable identity are kept unless an identical
      entry is already present.
    - anything unparseable or shape-mismatched: local wins outright
      (the pre-fix behavior), so a corrupt durable copy never blocks a
      persist.
    """
    if remote_text is None:
        remote_text = _store_get_text(_state_path(name))
    if not remote_text:
        return local_text
    try:
        local = json.loads(local_text)
        remote = json.loads(remote_text)
    except Exception:
        return local_text
    if isinstance(local, dict) and isinstance(remote, dict):
        if name == "veil_hold.json":
            merged = _merge_veil_hold(local, remote)
        else:
            merged = dict(remote)
            merged.update(local)
        return json.dumps(merged, indent=2, default=str)
    if isinstance(local, list) and isinstance(remote, list):
        def _identity(item):
            if not isinstance(item, dict):
                return None
            if item.get("vault_id"):
                return ("vault_id", item["vault_id"])
            if item.get("scan_id") and item.get("source_id"):
                return ("drift", item["scan_id"], item["source_id"], item.get("plane"))
            if item.get("signal_id"):
                return ("signal_id", item["signal_id"])
            return None

        merged_by_id: dict = {}
        order: list = []
        for item in remote + local:
            ident = _identity(item)
            if ident is None:
                if item not in order:
                    order.append(item)
                continue
            if ident not in merged_by_id:
                order.append(ident)
            merged_by_id[ident] = item  # local comes last: local wins
        out = [merged_by_id[o] if isinstance(o, tuple) else o for o in order]
        return json.dumps(out, indent=2, default=str)
    return local_text


def persist_state_files() -> dict:
    status: dict = {"backend": _backend(), "files": {}}
    if not enabled():
        status["reason"] = "durable backend not configured"
        return status
    mapping = {
        "vault_signals.json": config.VAULT_SIGNALS_PATH,
        "veil_hold.json": config.VEIL_HOLD_PATH,
        "veil_trajectories.json": config.VEIL_TRAJECTORIES_PATH,
        "vara_drift_log.json": config.DRIFT_LOG_PATH,
    }
    for name, path in mapping.items():
        if not path.is_file():
            status["files"][name] = "missing_local"
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            status["files"][name] = f"read_error:{type(e).__name__}"
            continue
        if _backend() == "blob":
            ok, outcome = _blob_merge_put_state(name, text)
            status["files"][name] = outcome
            continue

        text = _merge_state_text(name, text)
        ok = _store_put_text(_state_path(name), text, f"archive: state {name}")
        if ok and name == "veil_hold.json":
            # Non-Blob backends retain the existing best-effort repair.
            # GitHub/local backends do not expose this adapter's ETag CAS path.
            remote_after = _store_get_text(_state_path(name))
            if remote_after:
                try:
                    reconciled = _merge_veil_hold(
                        json.loads(text), json.loads(remote_after)
                    )
                    repaired = json.dumps(reconciled, indent=2, default=str)
                    if repaired != remote_after:
                        ok = _store_put_text(
                            _state_path(name), repaired,
                            "archive: reconcile Veil lifecycle state"
                        )
                except Exception:
                    ok = False
        status["files"][name] = "ok" if ok else "failed"
    return status


def hydrate_from_durable() -> dict:
    result: dict = {"backend": _backend(), "hydrated_scans": 0, "hydrated_state": 0}
    if not enabled():
        return result
    # Durable state BEFORE package seeding (audit 2026-11-27): the seeding
    # step inside ensure_writable_data_root() fills missing state files
    # from the package tree, so seeding first shadows the durable copies —
    # a fresh data root would boot from the stale package seed instead of
    # the archive. Fetch durable state first; seeding then fills only
    # what the archive does not have. (Previously invisible because the
    # default package path pointed at /var/task, which exists only on
    # Vercel; the repo-relative fallback made the shadowing real.)
    config.VARA_DATA_ROOT.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("vault_signals.json", "veil_hold.json", "veil_trajectories.json", "vara_drift_log.json"):
        dest = config.VARA_DATA_ROOT / name
        remote_text = _store_get_text(_state_path(name))
        if remote_text is None:
            continue
        try:
            if dest.exists():
                # Reconcile every durable state file into an existing warm
                # instance, not only Veil. Otherwise read-only requests can
                # observe stale Vault-signal, trajectory, or drift state
                # until that instance happens to perform a later write.
                local_text = dest.read_text(encoding="utf-8")
                try:
                    reconciled = _merge_state_text(name, local_text, remote_text)
                    if reconciled != local_text:
                        dest.write_text(reconciled, encoding="utf-8")
                        result["hydrated_state"] += 1
                except Exception:
                    # Preserve the local hot cache if either side is malformed.
                    pass
                continue
            dest.write_text(remote_text, encoding="utf-8")
            result["hydrated_state"] += 1
        except OSError:
            pass
    config.ensure_writable_data_root()
    for entry in load_index():
        filename = entry.get("file") or ""
        if not filename:
            continue
        dest = config.OUTPUT_DIR / filename
        if dest.exists():
            continue
        text = _store_get_text(_scan_path(filename))
        if text is None:
            continue
        try:
            dest.write_text(text, encoding="utf-8")
            result["hydrated_scans"] += 1
        except OSError:
            pass
    return result


def _budget_path() -> str:
    return _state_path("scan_budget.json")


def load_budget_state() -> Optional[dict]:
    """Read the scan-budget counters from the durable store, if any."""
    if not enabled():
        return None
    text = _store_get_text(_budget_path())
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_budget_state(state: dict) -> bool:
    if not enabled():
        return False
    body = json.dumps(state, indent=2, default=str)
    return _store_put_text(_budget_path(), body, "chore(archive): scan budget counters")


def list_durable_scans(limit: int = 20) -> list:
    return load_index()[:limit]


def fetch_durable_scan(scan_id: str):
    if not enabled() or not scan_id:
        return None
    sid = scan_id.strip()
    for entry in load_index():
        eid = str(entry.get("scan_id") or "")
        fname = str(entry.get("file") or "")
        if eid == sid or eid.startswith(sid) or fname.startswith(f"scan_{sid[:8]}"):
            text = _store_get_text(_scan_path(fname))
            if text is None:
                continue
            try:
                return json.loads(text)
            except Exception:
                return None
    short = sid.replace("-", "")[:8]
    text = _store_get_text(_scan_path(f"scan_{short}.json"))
    if text is not None:
        try:
            return json.loads(text)
        except Exception:
            return None
    return None

"""Volatile live-session registry for session-explorer.

Schema (v1): {"version": 1, "sessions": {session_id: entry}}
  entry = {"state": "working"|"idle"|"needs_input", "last_seen": iso8601,
           "transcript_path": str, "cwd": str, "pid": int (optional)}
  "pid" is present only when known (recorded at SessionStart).

This file is runtime-only: it is never merged into the index and never read by
retention/--gc. It reuses the index's atomic write (index.save) but keeps its
own load/mutate so a fresh file defaults to version 1 (index.load defaults to
v2). Concurrency: flock(LOCK_EX) on a sibling '.lock' file, write-temp-rename.
"""

from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from typing import Callable, Dict, Optional

from .index import save as _save  # generic atomic temp-rename writer

WORKING = "working"
IDLE = "idle"
# Blocked on a permission prompt (Notification hook, notification_type
# "permission_prompt"). Demoted back to WORKING by poll() once the transcript
# grows past `needs_input_at` (the prompt was answered and the tool ran) — no
# per-tool hook needed. Stop/UserPromptSubmit overwrite it as usual.
NEEDS_INPUT = "needs_input"
PERMISSION_PROMPT = "permission_prompt"
DEFAULT_TTL_SECONDS = 86400  # 24h backstop against PID reuse
_DEFAULT = {"version": 1, "sessions": {}}


def default_path_for(index_path: str) -> str:
    """Sibling of the index file (mirrors folder_store.default_path_for)."""
    return os.path.join(os.path.dirname(index_path), "session-explorer-live.json")


def load(path: str) -> dict:
    if not os.path.exists(path):
        return {**_DEFAULT, "sessions": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                return json.load(f)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except (json.JSONDecodeError, OSError):
        return {**_DEFAULT, "sessions": {}}


def mutate(path: str, fn: Callable[[dict], dict]) -> dict:
    lock_path = path + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)) or ".", exist_ok=True)
    with open(lock_path, "a") as lockf:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_EX)
        try:
            data = fn(load(path))
            _save(path, data)
            return data
        finally:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)


def record_event(path: str, *, event: str, session_id: str,
                 transcript_path: Optional[str] = None,
                 cwd: Optional[str] = None, pid: Optional[int] = None,
                 now: Optional[datetime] = None,
                 kind: Optional[str] = None) -> None:
    ts = (now or datetime.now(timezone.utc)).isoformat()

    def m(data: dict) -> dict:
        sessions = data.setdefault("sessions", {})
        data.setdefault("version", 1)
        if event == "SessionEnd":
            sessions.pop(session_id, None)
            return data
        entry = sessions.get(session_id, {})
        entry.pop("needs_input_at", None)
        if event == "SessionStart":
            entry["state"] = IDLE
            if transcript_path:
                entry["transcript_path"] = transcript_path
            if cwd:
                entry["cwd"] = cwd
            if pid is not None:
                entry["pid"] = pid
        elif event == "UserPromptSubmit":
            entry["state"] = WORKING
        elif event == "Notification" and kind == PERMISSION_PROMPT:
            entry["state"] = NEEDS_INPUT
            entry["needs_input_at"] = ts
            if transcript_path:
                entry["transcript_path"] = transcript_path
        elif event in ("Stop", "Notification"):
            entry["state"] = IDLE
        entry["last_seen"] = ts
        sessions[session_id] = entry
        return data

    mutate(path, m)


def _pid_alive(pid: Optional[int]) -> bool:
    if pid is None or pid <= 0:
        return False  # os.kill(0/-N, 0) targets process groups, not a single pid
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user
    except OSError:
        return False
    return True


def _age_seconds(last_seen: Optional[str], now: datetime) -> Optional[float]:
    if not last_seen:
        return None
    try:
        return (now - datetime.fromisoformat(last_seen)).total_seconds()
    except (ValueError, TypeError):
        return None


def _alive(entry: dict, now: datetime, ttl_seconds: int) -> bool:
    age = _age_seconds(entry.get("last_seen"), now)
    pid = entry.get("pid")
    if pid is not None:
        if not _pid_alive(pid):
            return False
        # alive unless it's both timestamped and older than the TTL backstop
        return age is None or age <= ttl_seconds
    # No pid -> TTL only.
    return age is not None and age <= ttl_seconds


def _answered(entry: dict) -> bool:
    """True when a needs_input entry's transcript was written after the prompt
    was recorded — the user answered it and the agent moved on. Any doubt
    (missing transcript, unparseable timestamp) keeps needs_input."""
    try:
        asked = datetime.fromisoformat(entry["needs_input_at"]).timestamp()
        return os.path.getmtime(entry["transcript_path"]) > asked
    except (KeyError, TypeError, ValueError, OSError):
        return False


def poll(path: str, *, now: Optional[datetime] = None,
         ttl_seconds: int = DEFAULT_TTL_SECONDS) -> Dict[str, str]:
    """Return {session_id: state} for live sessions, pruning dead ones from disk.

    Read-only in the common case; only rewrites the file when something died.
    """
    now = now or datetime.now(timezone.utc)
    data = load(path)
    sessions = data.get("sessions", {})
    survivors: Dict[str, str] = {}
    dead = []
    for sid, entry in sessions.items():
        if _alive(entry, now, ttl_seconds):
            state = entry.get("state", IDLE)
            if state == NEEDS_INPUT and _answered(entry):
                state = WORKING
            survivors[sid] = state
        else:
            dead.append(sid)
    if dead:
        # Prune by sid from the LOCK_SH snapshot. If one became live again
        # between read and lock it's wrongly dropped, but the next hook event
        # re-adds it -- acceptable for a transient indicator.
        def m(d: dict) -> dict:
            for sid in dead:
                d.get("sessions", {}).pop(sid, None)
            return d
        mutate(path, m)
    return survivors

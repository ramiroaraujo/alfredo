"""Durable cursor + session-id for the control daemon (JSON files under ALFREDO_HOME)."""
from __future__ import annotations

import json
from pathlib import Path

from alfredo import config


def _state_path() -> Path:
    return config.ALFREDO_HOME / "control-state.json"


def _session_path() -> Path:
    return config.ALFREDO_HOME / "control-session.json"


def read_cursor() -> tuple[str | None, str | None]:
    p = _state_path()
    if not p.exists():
        return (None, None)
    try:
        d = json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return (None, None)
    return (d.get("last_ts"), d.get("last_msg_id"))


def write_cursor(ts: str, msg_id: str) -> None:
    _state_path().write_text(json.dumps({"last_ts": ts, "last_msg_id": msg_id}))


def read_session() -> str | None:
    p = _session_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get("session_id") or None
    except (json.JSONDecodeError, OSError):
        return None


def write_session(session_id: str, *, now: str) -> None:
    p = _session_path()
    created = now
    if p.exists():
        created = json.loads(p.read_text()).get("created_at", now)
    p.write_text(json.dumps(
        {"session_id": session_id, "created_at": created, "last_used_at": now}))


def reset_session() -> None:
    _session_path().unlink(missing_ok=True)

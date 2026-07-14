"""Raw WhatsApp self-chat I/O for the control daemon (send + list, via wacli)."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd, run_wacli
from alfredo.sources.base import Runner

_MAX_PAGES = 100


def send_self(text: str, *, run: Runner = run_cmd) -> str | None:
    """Send a message to the self-chat; return the new MsgID (wacli `send --json`
    echoes `data.id`), or None if absent."""
    raw = run_wacli([config.WACLI_BIN, "send", "text",
                     "--to", config.own_jid(), "--message", text, "--json"], run=run)
    try:
        return (json.loads(raw).get("data") or {}).get("id")
    except (json.JSONDecodeError, AttributeError):
        return None


def list_self_messages(after: str | None, *, run: Runner = run_cmd,
                       limit: int = 200) -> list[dict]:
    """All self-chat messages since `after` (RFC3339), oldest first, deduped by MsgID.
    Paginates like the collector: wacli caps at `limit`, so advance --after until a
    short page. `--after` is EXCLUSIVE at whole-second granularity (spec §9.4); the
    MsgID dedup here is defensive against overlap when pages share a whole second."""
    jid = config.own_jid()
    out: list[dict] = []
    seen: set[str] = set()
    cursor = after
    for _ in range(_MAX_PAGES):
        args = [config.WACLI_BIN, "messages", "list",
                "--chat", jid, "--json", "--asc", "--limit", str(limit)]
        if cursor:
            args += ["--after", cursor]
        payload = json.loads(run_wacli(args, run=run))
        messages = (payload.get("data") or {}).get("messages") or []
        if not messages:
            break
        new_in_page = 0
        last_ts = cursor
        for m in messages:
            last_ts = m.get("Timestamp") or last_ts
            mid = m.get("MsgID")
            if mid in seen:
                continue
            seen.add(mid)
            new_in_page += 1
            out.append(m)
        if len(messages) < limit or new_in_page == 0:
            break
        cursor = last_ts
    return out

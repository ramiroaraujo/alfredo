"""Descubrimiento de canales nuevos (barrido → tier candidate)."""
from __future__ import annotations

import json

from alfredo import config, db
from alfredo.shell import run_cmd, run_wacli
from alfredo.sources.base import Runner


def _name_whitelisted(name, whitelist: list[str]) -> bool:
    return bool(name) and any(w in name.lower() for w in whitelist)


def discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 500) -> list[str]:
    payload = json.loads(run_wacli([config.WACLI_BIN, "chats", "list", "--json", "--limit", str(limit)], run=run))
    whitelist = [w.lower() for w in config.private_contacts()]
    nuevos: list[str] = []
    for chat in (payload.get("data") or []):  # data puede venir null
        kind = chat.get("kind")
        ext_id = chat.get("jid")
        if not ext_id or db.get_channel_by_ext(conn, ext_id) is not None:
            continue
        if kind == "group":
            tier = "candidate"
        elif kind == "dm" and _name_whitelisted(chat.get("name"), whitelist):
            tier = "watch"   # DM de contacto conocido → recolectar ya
        else:
            continue          # DM no-whitelisted / broadcast → ignorar
        db.upsert_channel(conn, kind="whatsapp", ext_id=ext_id,
                          name=chat.get("name") or ext_id, tier=tier)
        nuevos.append(ext_id)
    return nuevos

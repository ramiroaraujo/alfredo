"""Orquestador de sincronización con Mac Reminders (two-way)."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from alfredo import config, reminders, store
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_MARKER = re.compile(r"\[alfredo:(\d+)\]")
_BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _local_hhmm(source_ts) -> str | None:
    """RFC3339 UTC → 'dd/mm HH:MM' en hora de Buenos Aires. None si falta/no parsea."""
    if not source_ts:
        return None
    try:
        dt = datetime.fromisoformat(source_ts)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:        # date-only/naive (ej. ts de email) → no inventar hora local
        return None
    return dt.astimezone(_BA_TZ).strftime("%d/%m %H:%M")


def _gmail_url(source_ref) -> str | None:
    """Link de Gmail al mensaje exacto (búsqueda por Message-ID). None si no parece Message-ID."""
    if not source_ref or "@" not in source_ref:
        return None
    n = config.gmail_account_index()
    return f"https://mail.google.com/mail/u/{n}/#search/rfc822msgid:{quote(source_ref, safe='')}"


def build_notes(detail, channel_name: str, item_id: int, *,
                kind: str, source_ts=None, source_ref=None) -> str:
    parts = []
    if detail:
        parts.append(detail)
    if kind == "whatsapp":
        hhmm = _local_hhmm(source_ts)
        parts.append(f"vía {channel_name} · {hhmm}" if hhmm else f"vía {channel_name}")
    else:
        parts.append(f"vía {channel_name}")
        if kind == "email":
            url = _gmail_url(source_ref)
            if url:
                parts.append(url)
    parts.append(f"[alfredo:{item_id}]")
    return "\n".join(parts)


def sync(conn, *, run: Runner = run_cmd) -> dict:
    reminders.ensure_list(run=run)

    by_item: dict[int, dict] = {}
    marker_ids: dict[int, list[str]] = {}   # item_id → todos los external_id con su marcador
    for r in reminders.list_reminders(run=run):
        m = _MARKER.search(r["notes"])
        if m:
            iid = int(m.group(1))
            by_item[iid] = r
            if r["external_id"]:
                marker_ids.setdefault(iid, []).append(r["external_id"])

    pushed = done = dismissed = 0

    # Reconcile (reverse): items pusheados que siguen open en Alfredo.
    for row in conn.execute(
        "SELECT id, reminder_id FROM items "
        "WHERE reminder_synced_at IS NOT NULL AND status='open'"
    ).fetchall():
        rem = by_item.get(row["id"])
        if rem is None:
            store.mark_item(conn, row["id"], "dismissed")
            dismissed += 1
        elif rem["is_completed"]:
            store.mark_item(conn, row["id"], "done")
            done += 1
        elif not row["reminder_id"] and rem["external_id"]:
            store.set_reminder_id(conn, row["id"], rem["external_id"])

    # Forward de acciones por CLI: items done/dismissed/merged cuyo reminder sigue vivo.
    for row in conn.execute(
        "SELECT id, status FROM items "
        "WHERE status IN ('done','dismissed','merged')"
    ).fetchall():
        rem = by_item.get(row["id"])
        if rem is None:
            continue
        if row["status"] == "done" and not rem["is_completed"]:
            reminders.complete_reminder(rem["external_id"], run=run)
        elif row["status"] in ("dismissed", "merged"):
            reminders.delete_reminder(rem["external_id"], run=run)

    # Push (forward): acciones open sin sincronizar. Antes de recrear se borran TODOS
    # los reminders vivos con el marcador del item (no solo el reminder_id guardado):
    # cubre el reminder viejo de un update y cualquier huérfano de ciclos previos donde
    # reminder_id quedó NULL en la ventana entre push y reconcile → evita duplicados.
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       i.reminder_id, i.source_ref, i.source_ts, "
        "       c.name AS channel, c.kind AS ckind "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='action' AND i.reminder_synced_at IS NULL"
    ).fetchall():
        stale = list(marker_ids.get(row["id"], []))
        if row["reminder_id"] and row["reminder_id"] not in stale:
            stale.append(row["reminder_id"])
        for ext in stale:
            reminders.delete_reminder(ext, run=run)
        if row["reminder_id"]:
            store.set_reminder_id(conn, row["id"], None)
        reminders.add_reminder(
            title=row["title"],
            notes=build_notes(row["detail"], row["channel"], row["id"],
                              kind=row["ckind"], source_ts=row["source_ts"],
                              source_ref=row["source_ref"]),
            due_date=row["due_date"],
            due_time=row["due_time"],
            priority=row["urgency"] or "none",
            run=run,
        )
        store.mark_reminder_pushed(conn, row["id"])
        pushed += 1

    return {"pushed": pushed, "done": done, "dismissed": dismissed}

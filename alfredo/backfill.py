"""Backfill one-time de referencias rastreables (hora WhatsApp / link email) en reminders."""
from __future__ import annotations

from alfredo import reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import whatsapp
from alfredo.sources.base import Runner


def backfill_refs(conn, *, run: Runner = run_cmd) -> dict:
    # Pass 1: reconcilia para rellenar reminder_id de los reminders ya pusheados
    # (sin esto, forzar re-sync de un item con reminder_id NULL crearía un duplicado).
    reminders_sync.sync(conn, run=run)

    # WhatsApp: recuperar el source_ts faltante de items abiertos vía wacli.
    filled = 0
    rows = conn.execute(
        "SELECT i.id, i.source_ref, c.ext_id FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE c.kind='whatsapp' AND i.status='open' AND i.kind='accion' AND i.source_ts IS NULL"
    ).fetchall()
    for row in rows:
        try:
            ts = whatsapp.fetch_message_ts(row["ext_id"], row["source_ref"], run=run)
        except Exception:
            ts = None
        if ts:
            store.set_source_ts(conn, row["id"], ts)
            filled += 1

    # Forzar re-sync de los items con reminder vivo (reminder_id presente → delete+recreate).
    resynced = 0
    for row in conn.execute(
        "SELECT id FROM items WHERE status='open' AND kind='accion' AND reminder_id IS NOT NULL"
    ).fetchall():
        store.mark_for_resync(conn, row["id"])
        resynced += 1

    # Pass 2: re-pushea (borra el reminder viejo + recrea con notas enriquecidas).
    reminders_sync.sync(conn, run=run)
    return {"source_ts_filled": filled, "resynced": resynced}

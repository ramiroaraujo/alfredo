"""One-time backfill of traceable references (WhatsApp time / email link) in reminders."""
from __future__ import annotations

from alfredo import reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import whatsapp
from alfredo.sources.base import Runner


def backfill_refs(conn, *, run: Runner = run_cmd) -> dict:
    # Pass 1: reconcile to fill in reminder_id for already-pushed reminders
    # (without this, forcing a re-sync of an item with reminder_id NULL would create a duplicate).
    reminders_sync.sync(conn, run=run)

    # WhatsApp: recover the missing source_ts of open items via wacli.
    filled = 0
    rows = conn.execute(
        "SELECT i.id, i.source_ref, c.ext_id FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE c.kind='whatsapp' AND i.status='open' AND i.kind='action' AND i.source_ts IS NULL"
    ).fetchall()
    for row in rows:
        try:
            ts = whatsapp.fetch_message_ts(row["ext_id"], row["source_ref"], run=run)
        except Exception:
            ts = None
        if ts:
            store.set_source_ts(conn, row["id"], ts)
            filled += 1

    # Force a re-sync of items with a live reminder (reminder_id present → delete+recreate).
    resynced = 0
    for row in conn.execute(
        "SELECT id FROM items WHERE status='open' AND kind='action' AND reminder_id IS NOT NULL"
    ).fetchall():
        store.mark_for_resync(conn, row["id"])
        resynced += 1

    # Pass 2: re-push (deletes the old reminder + recreates it with enriched notes).
    reminders_sync.sync(conn, run=run)
    return {"source_ts_filled": filled, "resynced": resynced}

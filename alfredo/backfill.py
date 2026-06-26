"""One-time backfill of traceable references (WhatsApp time / email link) in reminders."""
from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from alfredo import classifier, deduper, reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import media, whatsapp
from alfredo.sources import transcribe as _transcribe
from alfredo.sources.base import Runner
from alfredo import db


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


def backfill_audio(conn, *, days: int = 7, run: Runner = run_cmd, now=None,
                   transcribe_fn: Callable[[str], str | None] = _transcribe.transcribe) -> dict:
    """Re-process WhatsApp voice notes from the last `days` days that earlier runs
    skipped: collect → transcribe → classify → dedup → store. Does NOT advance
    watermarks (so a normal run is unaffected) and does NOT sync (the caller does)."""
    now = now or datetime.now(timezone.utc)
    floor = (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")

    cands = []
    for ch in db.channels_by_tier(conn, ["core", "watch"]):
        if ch["kind"] != "whatsapp":
            continue
        for c in whatsapp.collect_whatsapp(ch["ext_id"], ch["name"], after=floor, run=run):
            if c.media_type == "audio":
                cands.append(c)
    if not cands:
        return {"audios": 0, "items": 0}

    enriched = media.enrich(cands, run=run, transcribe_fn=transcribe_fn)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(enriched, today=today, dismissed_hints=hints, run=run)
    try:
        result = deduper.resolve(conn, enriched, verdicts, run=run)
    except Exception as e:
        # Fallback: inserts without dedup rather than failing the whole backfill.
        print(f"deduper failed, inserting without dedup: {e}", file=sys.stderr)
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, enriched, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
        store.clear_calendar_synced(conn, u.item_id)
    return {"audios": len(cands), "items": res["inserted"]}

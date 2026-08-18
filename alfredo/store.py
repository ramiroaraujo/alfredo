"""Writes to the source of truth: items, watermarks, decisions."""
from __future__ import annotations

from alfredo import db
from alfredo.classifier import Verdict
from alfredo.sources import slack
from alfredo.sources.base import Candidate, SELF_SENDER

_DECISION_KIND = {"done": "done", "dismissed": "dismiss"}


def apply_verdicts(conn, cands: list[Candidate], verdicts: list[Verdict]) -> dict:
    by_ref = {c.source_ref: c for c in cands}
    inserted = skipped = 0
    new_by_kind: dict[str, int] = {}
    for v in verdicts:
        cand = by_ref.get(v.source_ref)
        if cand is None:
            continue
        channel = db.get_channel_by_ext(conn, cand.channel_ext_id)
        if channel is None:
            continue
        if cand.sender == SELF_SENDER:   # never create an item from an own message (ack context)
            continue
        cur = conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time,
                location, amount, who, confidence, agent_question,
                source_ref, source_excerpt, urgency, source_ts, is_event)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO NOTHING""",
            (channel["id"], v.kind, v.status, v.title, v.detail, v.due_date,
             v.due_time, v.location, v.amount, v.who, v.confidence,
             v.agent_question, cand.source_ref, cand.excerpt, v.urgency, cand.ts,
             int(v.is_event)),
        )
        if cur.rowcount:
            inserted += 1
            new_by_kind[v.kind] = new_by_kind.get(v.kind, 0) + 1
        else:
            skipped += 1
    conn.commit()
    return {"inserted": inserted, "skipped": skipped, "new_by_kind": new_by_kind}


def advance_watermarks(conn, cands: list[Candidate]) -> None:
    latest: dict[str, Candidate] = {}
    for c in cands:
        cur = latest.get(c.channel_ext_id)
        if cur is None or c.ts > cur.ts:
            latest[c.channel_ext_id] = c
    for ext_id, c in latest.items():
        db.set_watermark(conn, ext_id, c.ts, c.source_ref)


def recent_dismissed_titles(conn, limit: int = 20) -> list[str]:
    rows = conn.execute(
        "SELECT title FROM items WHERE status='dismissed' ORDER BY updated_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [r["title"] for r in rows]


def mark_item(conn, item_id: int, status: str) -> None:
    done_at = "datetime('now')" if status == "done" else "NULL"
    conn.execute(
        f"UPDATE items SET status=?, updated_at=datetime('now'), done_at={done_at} WHERE id=?",
        (status, item_id),
    )
    row = conn.execute("SELECT channel_id FROM items WHERE id=?", (item_id,)).fetchone()
    conn.execute(
        "INSERT INTO decisions (item_id, channel_id, kind) VALUES (?,?,?)",
        (item_id, row["channel_id"] if row else None, _DECISION_KIND.get(status, status)),
    )
    conn.commit()


def _ensure_followups_channel(conn) -> int:
    return db.upsert_channel(conn, kind="slack", ext_id=slack.FOLLOWUPS_EXT_ID,
                             name="@followups", tier="core")


def upsert_followups(conn, units, verdicts) -> dict:
    """Create/update an open 'followup' item per conversation in awaiting.
    Separate path from apply_verdicts: it does NOT go through the SELF_SENDER guard
    (it deliberately creates items from Ramiro's own messages). ext_url = clickable permalink."""
    by_key = {u.conv_key: u for u in units}
    chan_id = _ensure_followups_channel(conn)
    upserted = 0
    for v in verdicts:
        if not v.awaiting:
            continue
        u = by_key.get(v.conv_key)
        if u is None:
            continue
        title = f"Follow up with {v.who or '?'} re: {v.topic or u.ask_text}"
        conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time, location,
                amount, who, confidence, agent_question, source_ref, source_excerpt,
                urgency, source_ts, ext_status, ext_url)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO UPDATE SET
                 status='open', title=excluded.title, who=excluded.who,
                 urgency=excluded.urgency, source_excerpt=excluded.source_excerpt,
                 source_ts=excluded.source_ts, ext_url=excluded.ext_url,
                 ext_status='awaiting', updated_at=datetime('now')""",
            (chan_id, "followup", "open", title, v.reason, None, None, None, None,
             v.who, 1.0, None, v.conv_key, u.ask_text, v.urgency,
             slack._ts_to_rfc3339(u.ask_ts), "awaiting", u.permalink))
        upserted += 1
    conn.commit()
    return {"upserted": upserted}


def reconcile_followups(conn, awaiting_keys: set) -> int:
    """Open followup items whose conversation is no longer in awaiting → done
    (the other party replied or the ask was dropped). ClickUp-style reconcile pattern."""
    chan = db.get_channel_by_ext(conn, slack.FOLLOWUPS_EXT_ID)
    if chan is None:
        return 0
    closed = 0
    for row in conn.execute(
            "SELECT id, source_ref FROM items "
            "WHERE channel_id=? AND kind='followup' AND status='open'",
            (chan["id"],)).fetchall():
        if row["source_ref"] not in awaiting_keys:
            mark_item(conn, row["id"], "done")
            closed += 1
    return closed


def mark_reminder_pushed(conn, item_id: int) -> None:
    conn.execute(
        "UPDATE items SET reminder_synced_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    conn.commit()


def set_reminder_id(conn, item_id: int, reminder_id: str) -> None:
    conn.execute("UPDATE items SET reminder_id=? WHERE id=?", (reminder_id, item_id))
    conn.commit()


def update_item_fields(conn, item_id: int, *, title, detail, due_date,
                       due_time, urgency) -> None:
    """Update an item's fields and trigger a reminder re-sync: sets
    reminder_synced_at=NULL while keeping reminder_id, so that reminders_sync
    deletes the old reminder and recreates it (reminders-cli can't edit priority/date)."""
    conn.execute(
        "UPDATE items SET title=?, detail=?, due_date=?, due_time=?, urgency=?, "
        "reminder_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
        (title, detail, due_date, due_time, urgency, item_id),
    )
    conn.commit()


def mark_merged(conn, item_id: int, into_id: int) -> None:
    """Mark an item as absorbed into another (status 'merged' + auditable decision)."""
    conn.execute(
        "UPDATE items SET status='merged', updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    row = conn.execute("SELECT channel_id FROM items WHERE id=?", (item_id,)).fetchone()
    conn.execute(
        "INSERT INTO decisions (item_id, channel_id, kind, note) VALUES (?,?,?,?)",
        (item_id, row["channel_id"] if row else None, "merge", f"merged_into:{into_id}"),
    )
    conn.commit()


def set_source_ts(conn, item_id: int, source_ts: str) -> None:
    conn.execute("UPDATE items SET source_ts=? WHERE id=?", (source_ts, item_id))
    conn.commit()


def mark_for_resync(conn, item_id: int) -> None:
    """Force a reminder re-sync (synced_at=NULL) while keeping reminder_id (delete+recreate)."""
    conn.execute(
        "UPDATE items SET reminder_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    conn.commit()


def mark_dm_posted(conn, item_id: int, *, channel: str, ts: str) -> None:
    conn.execute("UPDATE items SET dm_channel=?, dm_ts=? WHERE id=?", (channel, ts, item_id))
    conn.commit()


def set_calendar_event_id(conn, item_id, ext_id) -> None:
    conn.execute("UPDATE items SET calendar_event_id=?, updated_at=datetime('now') WHERE id=?",
                 (ext_id, item_id))
    conn.commit()


def mark_calendar_synced(conn, item_id) -> None:
    conn.execute("UPDATE items SET calendar_synced_at=datetime('now'), updated_at=datetime('now') "
                 "WHERE id=?", (item_id,))
    conn.commit()


def clear_calendar_synced(conn, item_id) -> None:
    conn.execute("UPDATE items SET calendar_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
                 (item_id,))
    conn.commit()


def mark_dm_closed(conn, item_id: int) -> None:
    conn.execute("UPDATE items SET dm_closed_at=datetime('now') WHERE id=?", (item_id,))
    conn.commit()


def set_ext_url(conn, item_id: int, url: str) -> None:
    conn.execute("UPDATE items SET ext_url=? WHERE id=?", (url, item_id))
    conn.commit()


def items_to_post(conn):
    """Open items not yet posted to the self-DM (action/followup/uncertain)."""
    return conn.execute(
        "SELECT i.id, i.kind, i.title, i.detail, i.source_ref, i.source_ts, i.ext_url, "
        "       c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.dm_ts IS NULL "
        "  AND i.kind IN ('action','followup','uncertain') "
        "ORDER BY i.id").fetchall()


def items_open_posted(conn):
    """Open items already posted to the self-DM, with full fields: stale re-list candidates."""
    return conn.execute(
        "SELECT i.id, i.kind, i.title, i.detail, i.source_ref, i.source_ts, i.ext_url, "
        "       i.dm_channel, i.dm_ts, c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.dm_ts IS NOT NULL "
        "  AND i.kind IN ('action','followup','uncertain') "
        "ORDER BY i.id").fetchall()


def items_awaiting_reaction(conn):
    """Open items already posted: candidates to reconcile by reaction."""
    return conn.execute(
        "SELECT id, dm_channel, dm_ts FROM items "
        "WHERE status='open' AND dm_ts IS NOT NULL").fetchall()


def items_to_annotate_closed(conn):
    """Items closed via CLI/reaction whose message hasn't been struck through yet."""
    return conn.execute(
        "SELECT id, status, title, dm_channel, dm_ts FROM items "
        "WHERE status IN ('done','dismissed','merged') "
        "  AND dm_ts IS NOT NULL AND dm_closed_at IS NULL").fetchall()


def reconcile_answered(conn, resolved_item_ids) -> int:
    """Close (done) the open items the classifier judged already answered by Ramiro.
    Defensive: only touches those still 'open'. Mirrors reconcile_followups."""
    closed = 0
    for iid in resolved_item_ids:
        row = conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()
        if row and row["status"] == "open":
            mark_item(conn, iid, "done")
            closed += 1
    return closed

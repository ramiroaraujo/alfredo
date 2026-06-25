"""Sincronización con Google Calendar (eventos), espejo de reminders_sync."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from alfredo import config, store
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_TZ = "America/Argentina/Buenos_Aires"
_CAL_SUMMARY = "Alfredo"
_MARKER = re.compile(r"\[alfredo:(\d+)\]")


def event_body(title, due_date, due_time, location, detail, item_id: int) -> dict:
    desc_parts = [p for p in [detail, f"[alfredo:{item_id}]"] if p]
    body: dict = {"summary": title, "description": "\n".join(desc_parts)}
    if location:
        body["location"] = location
    if due_time:
        start = f"{due_date}T{due_time}:00"
        end_dt = datetime.fromisoformat(start) + timedelta(hours=1)
        body["start"] = {"dateTime": start, "timeZone": _TZ}
        body["end"] = {"dateTime": end_dt.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": _TZ}
    else:
        nxt = (datetime.fromisoformat(due_date) + timedelta(days=1)).strftime("%Y-%m-%d")
        body["start"] = {"date": due_date}
        body["end"] = {"date": nxt}
    return body


def _gws(args, *, run):
    return json.loads(run([config.GWS_BIN, "calendar", *args]))


def ensure_calendar(*, run: Runner = run_cmd) -> str:
    listing = _gws(["calendarList", "list", "--format", "json"], run=run)
    for c in (listing.get("items") or []):
        if c.get("summary") == _CAL_SUMMARY:
            return c["id"]
    created = _gws(["calendars", "insert", "--json", json.dumps({"summary": _CAL_SUMMARY}),
                    "--format", "json"], run=run)
    return created["id"]


def sync(conn, *, run: Runner = run_cmd, now=None) -> dict:
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    cal = ensure_calendar(run=run)
    created = updated = deleted = 0

    # Borrar eventos de items cancelados/mergeados.
    for row in conn.execute(
        "SELECT id, calendar_event_id FROM items "
        "WHERE calendar_event_id IS NOT NULL AND status IN ('dismissed','merged')"
    ).fetchall():
        _gws(["events", "delete",
              "--params", json.dumps({"calendarId": cal, "eventId": row["calendar_event_id"]})],
             run=run)
        store.set_calendar_event_id(conn, row["id"], None)
        deleted += 1

    # Push/update: eventos open, futuros, sin sincronizar.
    for row in conn.execute(
        "SELECT id, title, detail, due_date, due_time, location, calendar_event_id "
        "FROM items WHERE is_event=1 AND status='open' AND due_date >= ? "
        "AND calendar_synced_at IS NULL", (today,)
    ).fetchall():
        body = event_body(row["title"], row["due_date"], row["due_time"],
                          row["location"], row["detail"], row["id"])
        params = {"calendarId": cal}
        if row["calendar_event_id"]:
            params["eventId"] = row["calendar_event_id"]
            _gws(["events", "patch", "--json", json.dumps(body),
                  "--params", json.dumps(params), "--format", "json"], run=run)
            updated += 1
        else:
            ev = _gws(["events", "insert", "--json", json.dumps(body),
                       "--params", json.dumps(params), "--format", "json"], run=run)
            store.set_calendar_event_id(conn, row["id"], ev["id"])
            created += 1
        store.mark_calendar_synced(conn, row["id"])

    return {"created": created, "updated": updated, "deleted": deleted}

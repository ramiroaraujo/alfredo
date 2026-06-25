# Calendar routing + event identity — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Route events (birthdays, exams, meetings, holidays) to a dedicated Google Calendar, keeping actions in Reminders, with event identity that survives reschedules.

**Architecture:** An `is_event` flag orthogonal to `kind`. The classifier marks it; the deduper is extended to deduplicate events (not just actions) and produce Updates on reschedules; a new `calendar_sync` module (mirror of `reminders_sync`) creates/moves/deletes events in the "Alfredo" calendar via `gws-personal`, with identity via the `[alfredo:<id>]` marker + a `calendar_event_id` column.

**Tech Stack:** Python 3.14, sqlite3, pytest, `gws-personal calendar` (Google Calendar API CLI), `wacli`, `claude -p`.

## Global Constraints

- Every external CLI goes through `alfredo.shell` (`run_cmd`/`run_wacli`); in tests `run` is injected. Never call the real gws/wacli/claude in tests.
- `gws-personal` is the personal account binary (`config.GWS_BIN`). Calendar commands: `events insert|list|patch|delete --json <body> --params <urlparams>`, `calendarList list`, `calendars insert`.
- All-day events: body `{"start":{"date":"YYYY-MM-DD"},"end":{"date":"<day+1>"}}` (exclusive end). With a time: `{"start":{"dateTime":"YYYY-MM-DDTHH:MM:SS","timeZone":"America/Argentina/Buenos_Aires"},"end":{...}}`.
- Project TZ: `America/Argentina/Buenos_Aires` (already used in `reminders_sync._BA_TZ`).
- Identity marker: `[alfredo:<item_id>]` in the event `description`.
- Only events with `due_date >= today` are synced.
- The pipeline never aborts on a Calendar failure (try/except guard like reminders).
- Frequent commits, conventional commits in Spanish, with the Co-Authored-By + Claude-Session trailers.

---

### Task 1: New columns in `items`

**Files:**
- Modify: `alfredo/db.py` (`_ITEM_COLUMNS`)
- Test: `tests/test_db.py`

**Interfaces:**
- Produces: `is_event` (INTEGER 0/1), `calendar_event_id` (TEXT), `calendar_synced_at` (TEXT) columns in `items`, created idempotently by `db.init_db`.

- [ ] **Step 1: Write the failing test**

```python
def test_init_db_adds_calendar_columns(tmp_db):
    conn = db.connect(); db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"is_event", "calendar_event_id", "calendar_synced_at"} <= cols
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_db.py::test_init_db_adds_calendar_columns -v`
Expected: FAIL (columns missing).

- [ ] **Step 3: Implement — extend `_ITEM_COLUMNS` in `alfredo/db.py`**

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
    ("source_ts", "TEXT"),
    ("is_event", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_event_id", "TEXT"),
    ("calendar_synced_at", "TEXT"),
)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_db.py::test_init_db_adds_calendar_columns -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/db.py tests/test_db.py
git commit -m "feat(db): is_event/calendar_event_id/calendar_synced_at columns"
```

---

### Task 2: Classifier marks `is_event`

**Files:**
- Modify: `alfredo/classifier.py` (`Verdict`, `_rows_to_verdicts`)
- Modify: `alfredo/classifier_prompt.md`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: classifier dict rows with an optional `is_event` key (bool).
- Produces: `Verdict.is_event: bool` (default False).

- [ ] **Step 1: Write the failing test**

```python
def test_rows_to_verdicts_maps_is_event():
    from alfredo.classifier import _rows_to_verdicts
    rows = [
        {"ref": "A", "kind": "notice", "title": "Examen", "due_date": "2026-06-25", "is_event": True},
        {"ref": "B", "kind": "action", "title": "Pagar", "is_event": False},
    ]
    vs = {v.source_ref: v for v in _rows_to_verdicts(rows)}
    assert vs["A"].is_event is True
    assert vs["B"].is_event is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_classifier.py::test_rows_to_verdicts_maps_is_event -v`
Expected: FAIL (`Verdict` has no `is_event`).

- [ ] **Step 3: Implement**

In `alfredo/classifier.py`, add a field to the `Verdict` dataclass:

```python
    urgency: str = "none"
    is_event: bool = False
```

In `_rows_to_verdicts`, inside the `verdicts.append(Verdict(...))`, add:

```python
            urgency=urgency,
            is_event=bool(r.get("is_event")),
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_classifier.py::test_rows_to_verdicts_maps_is_event -v`
Expected: PASS.

- [ ] **Step 5: Update the prompt**

In `alfredo/classifier_prompt.md`, add to the output-JSON spec (alongside the other fields) an instruction equivalent to:

```
- "is_event": true si el item es un acontecimiento con fecha (cumpleaños, examen/prueba,
  reunión, taller, acto, feriado, salida). Poné la fecha en "due_date" y la hora en
  "due_time" si la hay, y "location" si se menciona. Un cumple al que hay que asistir es
  is_event=true Y kind="action" (dispara evento en calendario + recordatorio de la acción).
  Un examen es is_event=true, kind="notice". Un pago/transferencia es is_event=false.
```

- [ ] **Step 6: Run full classifier tests**

Run: `python -m pytest tests/test_classifier.py -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier.py alfredo/classifier_prompt.md tests/test_classifier.py
git commit -m "feat(classifier): mark is_event (events go to the calendar)"
```

---

### Task 3: Persist `is_event` + calendar id helpers in the store

**Files:**
- Modify: `alfredo/store.py` (`apply_verdicts`, new helpers)
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `Verdict.is_event`.
- Produces: items with `is_event` persisted; `store.set_calendar_event_id(conn, item_id, ext_id)`, `store.mark_calendar_synced(conn, item_id)`, `store.clear_calendar_synced(conn, item_id)`.

- [ ] **Step 1: Write the failing test**

```python
def test_apply_verdicts_persists_is_event(tmp_db):
    conn = db.connect(); db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    from alfredo.sources.base import Candidate
    from alfredo.classifier import Verdict
    cand = Candidate.from_text(channel_kind="whatsapp", channel_ext_id="g@g.us",
        channel_name="X", source_ref="A", sender="x", ts="2026-06-25T00:00:00Z", text="Examen")
    v = Verdict(source_ref="A", kind="notice", status="open", title="Examen",
                due_date="2026-06-25", is_event=True)
    store.apply_verdicts(conn, [cand], [v])
    row = conn.execute("SELECT is_event FROM items WHERE source_ref='A'").fetchone()
    assert row["is_event"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_store.py::test_apply_verdicts_persists_is_event -v`
Expected: FAIL (is_event is not inserted; stays at default 0).

- [ ] **Step 3: Implement — `apply_verdicts` inserts `is_event`**

In `alfredo/store.py`, in the `apply_verdicts` INSERT, add the `is_event` column to the column list and `int(v.is_event)` at the end of the values (next to `cand.ts`). Example of the change to the values and columns tuple:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/test_store.py::test_apply_verdicts_persists_is_event -v`
Expected: PASS.

- [ ] **Step 5: Write failing test for calendar id helpers**

```python
def test_calendar_id_helpers(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,source_ref,is_event) "
                 "VALUES (1,'notice','open','E','A',1)")
    iid = conn.execute("SELECT id FROM items WHERE source_ref='A'").fetchone()["id"]
    store.set_calendar_event_id(conn, iid, "evt123")
    store.mark_calendar_synced(conn, iid)
    r = conn.execute("SELECT calendar_event_id, calendar_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert r["calendar_event_id"] == "evt123" and r["calendar_synced_at"] is not None
    store.clear_calendar_synced(conn, iid)
    r2 = conn.execute("SELECT calendar_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert r2["calendar_synced_at"] is None
```

- [ ] **Step 6: Run to verify it fails**

Run: `python -m pytest tests/test_store.py::test_calendar_id_helpers -v`
Expected: FAIL (helpers don't exist).

- [ ] **Step 7: Implement helpers in `alfredo/store.py`**

```python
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
```

- [ ] **Step 8: Run to verify pass + full store tests**

Run: `python -m pytest tests/test_store.py -q`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat(store): persist is_event + calendar_event_id helpers"
```

---

### Task 4: Deduper deduplicates events (reschedules)

**Files:**
- Modify: `alfredo/deduper.py` (`resolve`)
- Test: `tests/test_deduper.py`

**Interfaces:**
- Consumes: `Verdict.is_event`.
- Produces: verdicts with `is_event` enter the semantic matching (not just `kind=='action'`); a reschedule of the same event produces an `Update`.

- [ ] **Step 1: Read current resolve**

Run: `sed -n '115,135p' alfredo/deduper.py`
Identify the `new_items = [v for v in verdicts if v.kind != "action"]` line and the loop that builds the dedup candidates (`to_match`/equivalent).

- [ ] **Step 2: Write the failing test**

```python
def test_resolve_dedups_event_reschedule(tmp_db, monkeypatch):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    # existing event-item: cumple Sam 27/6
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event) "
                 "VALUES (1,'notice','open','Cumple de Sam','2026-06-27','OLD',1)")
    from alfredo.classifier import Verdict
    # reschedule arrives: same event, new date
    v = Verdict(source_ref="NEW", kind="notice", status="open",
                title="Cumple de Sam", due_date="2026-06-26", is_event=True)
    # stub the LLM matcher so it says "it's the same event" (id of the old item)
    monkeypatch.setattr(deduper, "_match_llm", lambda *a, **k: [{"new": "NEW", "match_id": 1}])
    res = deduper.resolve(conn, [_cand("NEW")], [v], run=lambda *a, **k: "")
    assert any(u.item_id == 1 and u.due_date == "2026-06-26" for u in res.updates)
    assert all(getattr(n, "source_ref", None) != "NEW" for n in res.new_items)
```

(The `_cand` helper and the real matcher/function names —`_match_llm`, the shape of `Update`— are adjusted to whatever exists in `deduper.py` after Step 1; keep the spirit: event reschedule → `Update`, not `new_item`.)

- [ ] **Step 3: Run to verify it fails**

Run: `python -m pytest tests/test_deduper.py::test_resolve_dedups_event_reschedule -v`
Expected: FAIL (today the notice/events pass straight through to new_items; there is no Update).

- [ ] **Step 4: Implement**

In `resolve`, change the filter so that events also enter the matching. Replace:

```python
    new_items: list[Verdict] = [v for v in verdicts if v.kind != "action"]
    ...
    # candidatos a dedup: antes solo kind=='action'
```

with a condition that includes events:

```python
    def _dedups(v):
        return v.kind == "action" or v.is_event

    new_items: list[Verdict] = [v for v in verdicts if not _dedups(v)]
    to_match = [v for v in verdicts if _dedups(v)]
```

and use `to_match` where the actions were filtered before. The matching against existing items must also bring in the channel's open `is_event=1` items (broaden the "open items" SELECT to include `kind='action' OR is_event=1`). The match prompt/criterion must compare by **event identity (who + what), ignoring the date**, and must NOT merge two distinct events.

- [ ] **Step 5: Run to verify pass + full deduper tests**

Run: `python -m pytest tests/test_deduper.py -q`
Expected: PASS (including the old action-dedup tests).

- [ ] **Step 6: Commit**

```bash
git add alfredo/deduper.py tests/test_deduper.py
git commit -m "feat(deduper): deduplicate events for reschedules (not just actions)"
```

---

### Task 5: Event date-formatting helpers

**Files:**
- Create: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Produces: `calendar_sync.event_body(title, due_date, due_time, location, detail, item_id) -> dict` that builds the event body (all-day vs timed) with the `[alfredo:<id>]` marker in the description.

- [ ] **Step 1: Write the failing test**

```python
from alfredo import calendar_sync

def test_event_body_all_day_when_no_time():
    b = calendar_sync.event_body("Examen", "2026-06-25", None, None, "Naturales", 78)
    assert b["start"] == {"date": "2026-06-25"}
    assert b["end"] == {"date": "2026-06-26"}      # exclusive end (next day)
    assert "[alfredo:78]" in b["description"]
    assert b["summary"] == "Examen"

def test_event_body_timed_when_time_present():
    b = calendar_sync.event_body("Cumple", "2026-06-26", "13:30", "Altitude", "Sam", 85)
    assert b["start"]["dateTime"] == "2026-06-26T13:30:00"
    assert b["start"]["timeZone"] == "America/Argentina/Buenos_Aires"
    assert b["end"]["dateTime"] == "2026-06-26T14:30:00"   # +1h by default
    assert b["location"] == "Altitude"
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py -k event_body -v`
Expected: FAIL (module/function doesn't exist).

- [ ] **Step 3: Implement `alfredo/calendar_sync.py`**

```python
"""Sync with Google Calendar (events), a mirror of reminders_sync."""
from __future__ import annotations

from datetime import datetime, timedelta

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_TZ = "America/Argentina/Buenos_Aires"
_CAL_SUMMARY = "Alfredo"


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
```

- [ ] **Step 4: Run to verify it passes**

Run: `python -m pytest tests/test_calendar_sync.py -k event_body -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): event_body (all-day vs timed) with marker"
```

---

### Task 6: `ensure_calendar` — dedicated "Alfredo" calendar

**Files:**
- Modify: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Produces: `calendar_sync.ensure_calendar(*, run) -> str` (returns the calendarId; creates it if it doesn't exist).

- [ ] **Step 1: Write the failing test**

```python
import json

def test_ensure_calendar_returns_existing():
    def run(args, **kw):
        if "calendarList" in args and "list" in args:
            return json.dumps({"items": [{"id": "cal_alfredo", "summary": "Alfredo"}]})
        raise AssertionError("must not create if it already exists")
    assert calendar_sync.ensure_calendar(run=run) == "cal_alfredo"

def test_ensure_calendar_creates_when_missing():
    calls = []
    def run(args, **kw):
        calls.append(args)
        if "calendarList" in args and "list" in args:
            return json.dumps({"items": [{"id": "other", "summary": "Trabajo"}]})
        if "calendars" in args and "insert" in args:
            return json.dumps({"id": "cal_new", "summary": "Alfredo"})
        return "{}"
    assert calendar_sync.ensure_calendar(run=run) == "cal_new"
    assert any("insert" in c for c in calls)
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py -k ensure_calendar -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

```python
import json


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
```

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_calendar_sync.py -k ensure_calendar -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): ensure_calendar (dedicated Alfredo calendar)"
```

---

### Task 7: `sync` — push / update / delete events

**Files:**
- Modify: `alfredo/calendar_sync.py`
- Test: `tests/test_calendar_sync.py`

**Interfaces:**
- Consumes: `ensure_calendar`, `event_body`, `store.set_calendar_event_id`, `store.mark_calendar_synced`.
- Produces: `calendar_sync.sync(conn, *, run, now=None) -> dict` with `{"created","updated","deleted"}`.

- [ ] **Step 1: Write the failing test (push creates an all-day event and stores the id)**

```python
def test_sync_pushes_future_event(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="5to A", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event) "
                 "VALUES (1,'notice','open','Prueba Naturales','2026-06-26','A',1)")
    sent = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "list" in args: return json.dumps({"items": []})
        if "events" in args and "insert" in args:
            sent["body"] = json.loads(args[args.index("--json")+1])
            return json.dumps({"id": "evt1"})
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["created"] == 1
    assert sent["body"]["start"] == {"date": "2026-06-26"}
    row = conn.execute("SELECT calendar_event_id, calendar_synced_at FROM items WHERE source_ref='A'").fetchone()
    assert row["calendar_event_id"] == "evt1" and row["calendar_synced_at"] is not None
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_calendar_sync.py::test_sync_pushes_future_event -v`
Expected: FAIL (`sync` doesn't exist).

- [ ] **Step 3: Implement `sync` (push)**

```python
import re
from alfredo import store

_MARKER = re.compile(r"\[alfredo:(\d+)\]")


def sync(conn, *, run: Runner = run_cmd, now=None) -> dict:
    from datetime import datetime, timezone
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    cal = ensure_calendar(run=run)
    created = updated = deleted = 0

    # Delete events for cancelled/merged items.
    for row in conn.execute(
        "SELECT id, calendar_event_id FROM items "
        "WHERE calendar_event_id IS NOT NULL AND status IN ('dismissed','merged')"
    ).fetchall():
        _gws(["events", "delete",
              "--params", json.dumps({"calendarId": cal, "eventId": row["calendar_event_id"]})],
             run=run)
        store.set_calendar_event_id(conn, row["id"], None)
        deleted += 1

    # Push/update: open, future, unsynced events.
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
```

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_calendar_sync.py::test_sync_pushes_future_event -v`
Expected: PASS.

- [ ] **Step 5: Write failing test (update patches the same event)**

```python
def test_sync_patches_existing_event_on_reschedule(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event,"
                 "calendar_event_id,calendar_synced_at) "
                 "VALUES (1,'notice','open','Cumple Sam','2026-06-26','A',1,'evtX',NULL)")
    seen = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "patch" in args:
            seen["params"] = json.loads(args[args.index("--params")+1]); return json.dumps({"id":"evtX"})
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["updated"] == 1 and seen["params"]["eventId"] == "evtX"
```

- [ ] **Step 6: Run to verify pass (already covered by the implementation)**

Run: `python -m pytest tests/test_calendar_sync.py -q`
Expected: PASS.

- [ ] **Step 7: Write failing test (delete on cancellation)**

```python
def test_sync_deletes_event_for_dismissed_item(tmp_db):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="X", tier="watch")
    conn.execute("INSERT INTO items (channel_id,kind,status,title,due_date,source_ref,is_event,"
                 "calendar_event_id) VALUES (1,'notice','dismissed','Cancelado','2026-06-30','A',1,'evtZ')")
    deleted = {}
    def run(args, **kw):
        if "calendarList" in args: return json.dumps({"items":[{"id":"cal","summary":"Alfredo"}]})
        if "events" in args and "delete" in args:
            deleted["params"]=json.loads(args[args.index("--params")+1]); return "{}"
        return "{}"
    from datetime import datetime, timezone
    res = calendar_sync.sync(conn, run=run, now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert res["deleted"] == 1 and deleted["params"]["eventId"] == "evtZ"
```

- [ ] **Step 8: Run full calendar_sync tests**

Run: `python -m pytest tests/test_calendar_sync.py -q`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add alfredo/calendar_sync.py tests/test_calendar_sync.py
git commit -m "feat(calendar): sync push/update/delete events with identity"
```

---

### Task 8: Wire into the pipeline + re-sync on reschedule

**Files:**
- Modify: `alfredo/cli.py` (`run_pipeline`)
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `calendar_sync.sync`, `store.clear_calendar_synced`.
- Produces: the pipeline creates/updates events; an `Update` from the deduper on an event-item clears `calendar_synced_at` so it gets re-synced.

- [ ] **Step 1: Write the failing test**

```python
def test_run_pipeline_syncs_calendar_for_event(tmp_db, monkeypatch):
    conn = db.connect(); db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="5to A", tier="watch")
    from alfredo.sources.base import Candidate
    from alfredo.classifier import Verdict
    cand = Candidate.from_text(channel_kind="whatsapp", channel_ext_id="g@g.us",
        channel_name="5to A", source_ref="A", sender="x", ts="2026-06-26T00:00:00Z", text="Examen")
    monkeypatch.setattr(cli.discovery, "discover_whatsapp_channels", lambda conn, **kw: None)
    monkeypatch.setattr(cli.collector, "collect_new", lambda conn, **kw: [cand])
    monkeypatch.setattr(cli.media, "enrich", lambda cands, **kw: cands)
    monkeypatch.setattr(cli.classifier, "classify", lambda cands, **kw: [
        Verdict(source_ref="A", kind="notice", status="open", title="Examen",
                due_date="2026-06-26", is_event=True)])
    monkeypatch.setattr(cli.reminders_sync, "sync", lambda conn, **kw: {"pushed":0,"done":0,"dismissed":0})
    captured = {}
    def fake_cal_sync(conn, **kw):
        captured["called"] = True
        return {"created": 1, "updated": 0, "deleted": 0}
    monkeypatch.setattr(cli.calendar_sync, "sync", fake_cal_sync)
    from datetime import datetime, timezone
    cli.run_pipeline(conn, run=lambda *a, **k: "{}", notify=False,
                     now=datetime(2026,6,25,tzinfo=timezone.utc))
    assert captured.get("called")
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_cli.py::test_run_pipeline_syncs_calendar_for_event -v`
Expected: FAIL (`cli.calendar_sync` doesn't exist / isn't called).

- [ ] **Step 3: Implement — import and wire into `alfredo/cli.py`**

Add the import:

```python
from alfredo import backfill, calendar_sync, classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
```

In `run_pipeline`, after applying the deduper's updates and before `advance_watermarks`, clear `calendar_synced_at` on the updated event-items:

```python
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
        store.clear_calendar_synced(conn, u.item_id)   # reschedule → re-sync the event
```

And after `reminders_sync.sync(...)`, add the calendar sync with a guard:

```python
    cal_res = {"created": 0, "updated": 0, "deleted": 0}
    try:
        cal_res = calendar_sync.sync(conn, run=run, now=now)
    except Exception as e:   # don't abort the pipeline if Calendar/permission fails
        print(f"calendar_sync failed: {e}", file=sys.stderr)
```

Include `cal_res` in the return dict: `"calendar": cal_res`.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest tests/test_cli.py::test_run_pipeline_syncs_calendar_for_event -v`
Expected: PASS.

- [ ] **Step 5: Run full suite**

Run: `python -m pytest -q`
Expected: PASS (the whole suite).

- [ ] **Step 6: Commit**

```bash
git add alfredo/cli.py tests/test_cli.py
git commit -m "feat(cli): wire calendar_sync + re-sync events on reschedule"
```

---

### Task 9: Live verification (gws all-day vs timed) + smoke

**Files:** none (manual verification, no code is committed).

**Interfaces:** confirms the `event_body` bodies are accepted by the real API.

- [ ] **Step 1: Create a test all-day event (real)**

Run:
```bash
gws-personal calendar events insert \
  --json '{"summary":"Alfredo TEST all-day","start":{"date":"2026-12-01"},"end":{"date":"2026-12-02"},"description":"[alfredo:0] test"}' \
  --params '{"calendarId":"primary"}' --format json
```
Expected: JSON with an `id`. If the API rejects the format, adjust `event_body` and its tests.

- [ ] **Step 2: Create a test timed event (real)**

Run:
```bash
gws-personal calendar events insert \
  --json '{"summary":"Alfredo TEST timed","start":{"dateTime":"2026-12-01T13:30:00","timeZone":"America/Argentina/Buenos_Aires"},"end":{"dateTime":"2026-12-01T14:30:00","timeZone":"America/Argentina/Buenos_Aires"},"description":"[alfredo:0] test"}' \
  --params '{"calendarId":"primary"}' --format json
```
Expected: JSON with an `id`.

- [ ] **Step 3: Delete the two test events**

Run: `gws-personal calendar events delete --params '{"calendarId":"primary","eventId":"<id>"}'` for each one.

- [ ] **Step 4: Real pipeline smoke**

Run: `python -m alfredo run` and check in the "Alfredo" calendar that Mia's exam appears (item 78, 25/6 — if it already passed, use an existing future event like Alex 26/6 / Sam 26/6). Confirm they aren't duplicated on a re-run.

- [ ] **Step 5: Backfill of existing events (one-time)**

The already-existing event-items have `calendar_synced_at` NULL → the first `alfredo run` after the deploy pushes them to the calendar automatically. Check the count in the output (`calendar={created:...}`) and that Sam (85/86) and Alex (141) appear only once.

---

## Self-Review

**Spec coverage:**
- is_event classification → Task 2 ✓
- Data model (is_event/calendar_event_id/calendar_synced_at) → Task 1, 3 ✓
- Routing event→Calendar / action→Reminders / both → Task 7 (calendar) + existing reminders_sync; the "both" falls out naturally because is_event and kind are orthogonal (an item with is_event=1 and kind=action triggers both syncs) ✓
- calendar_sync mirror of reminders_sync (dedicated calendar, marker) → Task 6, 7 ✓
- Identity / reschedules → Task 4 (dedup events) + Task 8 (clear_calendar_synced) + Task 7 (patch) ✓
- Cancellation → Task 7 (delete for dismissed/merged) ✓
- all-day vs timed → Task 5 + Task 9 (real verification) ✓
- A past event is not synced → Task 7 (`due_date >= today`) ✓
- Pipeline does not abort on a Calendar failure → Task 8 (try/except) ✓

**Placeholders:** Task 4 makes it explicit that the deduper's internal names (`_match_llm`, the shape of `Update`, the `_cand` helper) are adjusted to whatever exists after reading `deduper.py` (Step 1) — it's the only part that depends on code not shown here, which is why Step 1 is "read and locate". The rest has complete code.

**Type consistency:** `event_body(title, due_date, due_time, location, detail, item_id)`, `ensure_calendar(*, run)->str`, `sync(conn,*,run,now)->dict`, `store.set_calendar_event_id/mark_calendar_synced/clear_calendar_synced(conn,item_id[,ext_id])`, `Verdict.is_event` — used consistently across tasks.

## Notes
- Inverse reconcile (an event deleted by hand in Calendar → item dismissed) is **out** of this plan (future), just as it was framed as optional in the spec.
- The classifier prompt (Task 2) is the point most sensitive to quality; tune it with real examples if it marks is_event wrong.

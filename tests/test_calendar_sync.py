import json

from alfredo import calendar_sync, db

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

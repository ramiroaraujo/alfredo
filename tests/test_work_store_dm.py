from alfredo import db, store
from alfredo.work.context import work_conn


def _channel(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="C9", name="#eng", tier="core")


def _item(conn, ch, *, kind="action", status="open", title="t", ref="C9:1.0",
          detail=None, source_ts=None):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, detail, source_ref, source_ts) "
        "VALUES (?,?,?,?,?,?,?)", (ch, kind, status, title, detail, ref, source_ts))
    conn.commit()
    return cur.lastrowid


def test_migration_adds_dm_columns(work_db):
    conn = work_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"dm_channel", "dm_ts", "dm_closed_at"} <= cols


def test_mark_dm_posted_and_awaiting(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch)
    assert store.items_awaiting_reaction(conn) == []          # not posted yet
    store.mark_dm_posted(conn, iid, channel="D1", ts="111.222")
    rows = store.items_awaiting_reaction(conn)
    assert len(rows) == 1 and rows[0]["dm_channel"] == "D1" and rows[0]["dm_ts"] == "111.222"


def test_items_to_post_filters(work_db):
    conn = work_conn()
    ch = _channel(conn)
    keep = _item(conn, ch, kind="action", ref="C9:1")
    _item(conn, ch, kind="uncertain", ref="C9:2")                # included
    _item(conn, ch, kind="followup", ref="C9:3")           # included
    _item(conn, ch, kind="notice", ref="C9:4")                 # excluded (kind)
    _item(conn, ch, kind="action", status="done", ref="C9:5") # excluded (closed)
    posted = _item(conn, ch, kind="action", ref="C9:6")
    store.mark_dm_posted(conn, posted, channel="D1", ts="9.9") # excluded (already posted)
    ids = [r["id"] for r in store.items_to_post(conn)]
    assert keep in ids and len(ids) == 3


def test_set_ext_url(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch)
    store.set_ext_url(conn, iid, "https://x/p1")
    assert conn.execute("SELECT ext_url FROM items WHERE id=?", (iid,)).fetchone()[0] == "https://x/p1"


def test_annotate_closed_lifecycle(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch, status="done")
    store.mark_dm_posted(conn, iid, channel="D1", ts="111.222")
    rows = store.items_to_annotate_closed(conn)
    assert len(rows) == 1 and rows[0]["status"] == "done"
    store.mark_dm_closed(conn, iid)
    assert store.items_to_annotate_closed(conn) == []         # already annotated

from alfredo import db


def test_init_db_creates_tables(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"channels", "items", "watermarks", "decisions"} <= names


def test_init_db_is_idempotent(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.init_db(conn)  # must not blow up
    assert conn.execute("SELECT count(*) FROM channels").fetchone()[0] == 0


def test_upsert_channel_inserts_then_returns_same_id(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    again = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X2", tier="watch")
    assert cid == again
    row = db.get_channel_by_ext(conn, "x@g.us")
    assert row["tier"] == "core"  # does not overwrite existing tier
    assert row["name"] == "X2"    # but does update name


def test_watermark_roundtrip(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    assert db.get_watermark(conn, "x@g.us") is None
    db.set_watermark(conn, "x@g.us", "2026-06-01T00:00:00Z", "MSG1")
    db.set_watermark(conn, "x@g.us", "2026-06-02T00:00:00Z", "MSG2")
    wm = db.get_watermark(conn, "x@g.us")
    assert wm["last_ts"] == "2026-06-02T00:00:00Z"
    assert wm["last_msg_id"] == "MSG2"


def test_channels_by_tier(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="a@g.us", name="A", tier="core")
    db.upsert_channel(conn, kind="whatsapp", ext_id="b@g.us", name="B", tier="ignored")
    rows = db.channels_by_tier(conn, ["core", "watch"])
    assert [r["ext_id"] for r in rows] == ["a@g.us"]


def test_init_db_has_reminder_columns(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols


def test_migrate_adds_columns_to_old_items_table(tmp_db):
    conn = db.connect()
    # Simulates an old items schema without the new columns. Includes status and
    # due_date because schema.sql creates indexes on those columns (idx_items_status,
    # idx_items_due) and init_db's unconditional executescript recreates them.
    conn.executescript(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
        "kind TEXT, status TEXT, title TEXT, due_date TEXT, source_ref TEXT)"
    )
    conn.commit()
    db.init_db(conn)  # must migrate without breaking
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols


def test_migrate_adds_source_ts_to_old_db(tmp_db):
    conn = db.connect()
    # "old" items table without the new columns
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
                 "kind TEXT, status TEXT, title TEXT, source_ref TEXT)")
    db._migrate(conn, db._ITEM_COLUMNS)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "source_ts" in cols


def test_init_db_adds_calendar_columns(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"is_event", "calendar_event_id", "calendar_synced_at"} <= cols

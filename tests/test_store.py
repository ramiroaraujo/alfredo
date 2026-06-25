from alfredo import db, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref, ts, text="hola"):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J", ts=ts, text=text)


def test_apply_verdicts_inserts_items(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z", "pagar cuota")]
    verdicts = [Verdict(source_ref="M1", kind="action", status="open",
                        title="Pagar cuota", due_date="2026-06-25", confidence=0.9)]
    res = store.apply_verdicts(conn, cands, verdicts)
    assert res["inserted"] == 1
    row = conn.execute("SELECT * FROM items WHERE source_ref='M1'").fetchone()
    assert row["title"] == "Pagar cuota"
    assert row["status"] == "open"
    assert row["source_excerpt"] == "pagar cuota"


def test_apply_verdicts_returns_new_by_kind(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z"), _cand("M2", "2026-06-20T11:00:00Z")]
    verdicts = [
        Verdict(source_ref="M1", kind="action", status="open", title="A", confidence=0.9),
        Verdict(source_ref="M2", kind="notice", status="open", title="B", confidence=0.9),
    ]
    res = store.apply_verdicts(conn, cands, verdicts)
    assert res["new_by_kind"] == {"action": 1, "notice": 1}


def test_apply_verdicts_dedups_by_source_ref(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    v = [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)]
    store.apply_verdicts(conn, cands, v)
    res2 = store.apply_verdicts(conn, cands, v)  # idempotente
    assert res2["inserted"] == 0 and res2["skipped"] == 1
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1


def test_advance_watermarks_sets_max_ts(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z"), _cand("M2", "2026-06-21T09:00:00Z")]
    store.advance_watermarks(conn, cands)
    wm = db.get_watermark(conn, "x@g.us")
    assert wm["last_ts"] == "2026-06-21T09:00:00Z"
    assert wm["last_msg_id"] == "M2"


def test_mark_item_records_decision(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z", "rifa")],
        [Verdict(source_ref="M1", kind="action", status="open", title="Rifa", confidence=0.9)])
    item_id = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_item(conn, item_id, "dismissed")
    row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "dismissed"
    dec = conn.execute("SELECT * FROM decisions WHERE item_id=?", (item_id,)).fetchone()
    assert dec["kind"] == "dismiss"
    assert "Rifa" in store.recent_dismissed_titles(conn)


def test_apply_verdicts_persists_urgency(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    v = [Verdict(source_ref="M1", kind="action", status="open",
                 title="T", confidence=0.9, urgency="high")]
    store.apply_verdicts(conn, cands, v)
    row = conn.execute("SELECT urgency FROM items WHERE source_ref='M1'").fetchone()
    assert row["urgency"] == "high"


def test_mark_reminder_pushed_sets_synced_at(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    row = conn.execute("SELECT reminder_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_synced_at"] is not None


def test_set_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_reminder_id(conn, iid, "EXT-123")
    row = conn.execute("SELECT reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_id"] == "EXT-123"


def test_update_item_fields_triggers_resync(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "EXT-1")
    store.update_item_fields(conn, iid, title="T2", detail="d", due_date="2026-07-01",
                             due_time=None, urgency="high")
    row = conn.execute(
        "SELECT title, urgency, reminder_id, reminder_synced_at FROM items WHERE id=?",
        (iid,)).fetchone()
    assert row["title"] == "T2" and row["urgency"] == "high"
    assert row["reminder_id"] == "EXT-1"          # se conserva
    assert row["reminder_synced_at"] is None        # re-sync disparado


def test_mark_merged_sets_status_and_decision(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_merged(conn, iid, 42)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "merged"
    dec = conn.execute("SELECT kind, note FROM decisions WHERE item_id=?", (iid,)).fetchone()
    assert dec["kind"] == "merge" and dec["note"] == "merged_into:42"


def test_apply_verdicts_persists_source_ts(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    store.apply_verdicts(conn, cands,
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    row = conn.execute("SELECT source_ts FROM items WHERE source_ref='M1'").fetchone()
    assert row["source_ts"] == "2026-06-20T10:00:00Z"


def test_set_source_ts(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_source_ts(conn, iid, "2026-06-01T01:03:41Z")
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] == "2026-06-01T01:03:41Z"


def test_apply_verdicts_skips_own_message(tmp_db):
    from alfredo.sources.base import SELF_SENDER
    conn = _setup(tmp_db)
    cands = [Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref="MINE", sender=SELF_SENDER,
        ts="2026-06-20T10:00:00Z", text="hoy te paso")]
    # un verdict (mal comportado) que referencia el mensaje propio de Ramiro
    store.apply_verdicts(conn, cands,
        [Verdict(source_ref="MINE", kind="action", status="open", title="T", confidence=0.9)])
    assert conn.execute("SELECT count(*) FROM items WHERE source_ref='MINE'").fetchone()[0] == 0


def test_mark_for_resync_keeps_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "E1")
    store.mark_for_resync(conn, iid)
    row = conn.execute("SELECT reminder_synced_at, reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_synced_at"] is None
    assert row["reminder_id"] == "E1"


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

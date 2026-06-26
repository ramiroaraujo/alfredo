import json
from datetime import datetime, timezone

from alfredo import backfill, db, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate

_NOW = datetime(2026, 6, 26, 12, 0, tzinfo=timezone.utc)


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="Grupo X", tier="core")
    return conn


def _pushed_item_without_ts(conn):
    store.apply_verdicts(conn,
        [Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
            channel_name="Grupo X", source_ref="MID1", sender="J",
            ts="2026-06-01T01:03:41Z", text="t")],
        [Verdict(source_ref="MID1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='MID1'").fetchone()[0]
    # simulate an old item: already pushed with a live reminder but WITHOUT source_ts
    conn.execute("UPDATE items SET source_ts=NULL, reminder_synced_at=datetime('now'), "
                 "reminder_id='E1' WHERE id=?", (iid,))
    conn.commit()
    return iid


def test_backfill_refs_fills_ts_and_resyncs(tmp_db):
    conn = _setup(tmp_db)
    iid = _pushed_item_without_ts(conn)
    calls = []
    def run(args, **kw):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\n"
        if "messages" in args and "show" in args:
            return json.dumps({"success": True, "data": {"Timestamp": "2026-06-01T01:03:41Z"}})
        if "show" in args and "--format" in args:   # reminders show
            return json.dumps([{"externalId": "E1", "isCompleted": False,
                                "notes": f"[alfredo:{iid}]", "title": "T"}])
        return ""
    res = backfill.backfill_refs(conn, run=run)
    assert res["source_ts_filled"] == 1
    assert res["resynced"] >= 1
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] == "2026-06-01T01:03:41Z"
    assert any("messages" in c and "show" in c for c in calls)      # queried wacli
    assert any("delete" in c and "E1" in c for c in calls)          # deleted the old reminder
    assert any("add" in c for c in calls)                           # recreated it


def test_backfill_refs_isolates_wacli_failure(tmp_db):
    conn = _setup(tmp_db)
    iid = _pushed_item_without_ts(conn)
    def run(args, **kw):
        if "show-lists" in args:
            return "Alfredo\n"
        if "messages" in args and "show" in args:
            return json.dumps({"success": False, "data": None, "error": "not found"})
        if "show" in args and "--format" in args:
            return json.dumps([{"externalId": "E1", "isCompleted": False,
                                "notes": f"[alfredo:{iid}]", "title": "T"}])
        return ""
    res = backfill.backfill_refs(conn, run=run)
    assert res["source_ts_filled"] == 0                              # wacli gave no ts
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] is None
    assert res["resynced"] >= 1                                      # still re-syncs, does not crash


def test_backfill_audio_transcribes_and_stores(tmp_db, monkeypatch):
    conn = _setup(tmp_db)   # one 'core' whatsapp channel: x@g.us

    # collect_whatsapp returns one audio + one text message; backfill keeps only audio.
    def run(args, **kw):
        if "messages" in args and "list" in args:
            return json.dumps({"success": True, "data": {"messages": [
                {"MsgID": "AUD1", "MediaType": "audio", "Timestamp": "2026-06-25T10:00:00Z",
                 "SenderName": "Vecina", "MediaCaption": "[audio]"},
                {"MsgID": "TXT1", "Timestamp": "2026-06-25T11:00:00Z",
                 "SenderName": "Vecina", "Text": "hola"},
            ]}})
        if "media" in args and "download" in args:
            return json.dumps({"success": True, "data": {"path": "/v.ogg"}})
        raise AssertionError(f"unexpected call: {args}")

    # Stub the LLM stages so the test stays offline.
    monkeypatch.setattr(backfill.classifier, "classify",
        lambda cands, **kw: [Verdict(source_ref=c.source_ref, kind="action",
                                     status="open", title=c.text, confidence=0.9)
                             for c in cands])
    monkeypatch.setattr(backfill.deduper, "resolve",
        lambda conn, cands, verdicts, **kw: backfill.deduper.ResolveResult(
            new_items=verdicts, updates=[]))

    res = backfill.backfill_audio(conn, days=7, now=_NOW, run=run,
                                  transcribe_fn=lambda p: "buscar a las 15hs el lunes")
    assert res == {"audios": 1, "items": 1}
    row = conn.execute("SELECT title FROM items WHERE source_ref='AUD1'").fetchone()
    assert row is not None and row[0] == "buscar a las 15hs el lunes"
    # text message was NOT processed by the audio backfill
    assert conn.execute("SELECT 1 FROM items WHERE source_ref='TXT1'").fetchone() is None
    # watermarks untouched
    assert db.get_watermark(conn, "x@g.us") is None


def test_backfill_audio_no_audios_is_a_noop(tmp_db, monkeypatch):
    conn = _setup(tmp_db)

    def run(args, **kw):
        if "messages" in args and "list" in args:
            return json.dumps({"success": True, "data": {"messages": [
                {"MsgID": "TXT1", "Timestamp": "2026-06-25T11:00:00Z",
                 "SenderName": "V", "Text": "hola"}]}})
        raise AssertionError("must not download/classify when there are no audios")

    res = backfill.backfill_audio(conn, days=7, now=_NOW, run=run,
                                  transcribe_fn=lambda p: "x")
    assert res == {"audios": 0, "items": 0}

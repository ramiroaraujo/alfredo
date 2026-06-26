import json
from datetime import datetime, timezone

from tests.conftest import load_fixture
from alfredo import cli, db
from alfredo.seeds import seed_channels
from alfredo.sources.base import Candidate


def test_run_pipeline_enriches_media_before_classify(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="g@g.us", name="5to A", tier="watch")

    media_cand = Candidate.from_text(
        channel_kind="whatsapp", channel_ext_id="g@g.us", channel_name="5to A",
        source_ref="DOC", sender="Melody", ts="2026-06-21T01:00:00Z",
        text="[adjunto: inv.pdf]", media_type="document")

    monkeypatch.setattr(cli.discovery, "discover_whatsapp_channels", lambda conn, **kw: None)
    monkeypatch.setattr(cli.collector, "collect_new", lambda conn, **kw: [media_cand])
    monkeypatch.setattr(cli.reminders_sync, "sync", lambda conn, **kw: {"pushed": 0, "done": 0, "dismissed": 0})

    seen = {}

    def fake_classify(cands, **kw):
        seen["texts"] = [c.text for c in cands]
        return []

    monkeypatch.setattr(cli.classifier, "classify", fake_classify)

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/inv.pdf"}})
        if "claude" in args[0] or args[0] == "claude":
            return json.dumps({"is_error": False, "result": "Cumple Sam 26/6 13:30 Altitude."})
        return "{}"

    cli.run_pipeline(conn, run=run, notify=False,
                     now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    # The classifier saw the vision-enriched text, not the bare '[adjunto: ...]'.
    assert any("Altitude" in t for t in seen["texts"])


def test_run_pipeline_end_to_end(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000001@g.us",
                      name="Grupo Core Uno", tier="core")

    def run(args, **kw):
        if args[0].endswith("wacli") or args[0] == "wacli":
            if "messages" in args:
                return load_fixture("wacli_messages.json")
            if "chats" in args:
                return load_fixture("wacli_chats.json")
            if "send" in args:
                return ""
        if "claude" in args[0] or args[0] == "claude":
            return load_fixture("classifier_result.json")
        if args[0].endswith("reminders") or args[0] == "reminders":
            if "show-lists" in args:
                return "Alfredo\n"
            if "show" in args and "--format" in args:
                return "[]"
            return ""
        return "{}"

    res = cli.run_pipeline(conn, run=run,
                           now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert res["items"] >= 1
    # The classified action was pushed to Reminders.
    assert res["reminders"]["pushed"] >= 1
    assert conn.execute(
        "SELECT count(*) FROM items WHERE reminder_synced_at IS NOT NULL"
    ).fetchone()[0] >= 1


def test_main_seed_then_channels_filters_by_tier(tmp_db, local_config, capsys):
    assert cli.main(["seed", "--no-run"]) == 0
    cli.main(["channels", "--tier", "core"])
    out = capsys.readouterr().out
    # The --tier core filter must show core channels and NOT the candidate ones.
    assert "Grupo Core Uno" in out
    assert "Grupo Candidato" not in out


def test_main_channels_set_promotes_tier(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000099@g.us",
                      name="Nuevo", tier="candidate")
    assert cli.main(["channels", "set", "120363000000000099@g.us", "core"]) == 0
    assert db.connect().execute(
        "SELECT tier FROM channels WHERE ext_id='120363000000000099@g.us'"
    ).fetchone()[0] == "core"


def test_main_item_dismiss(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, source_ref) "
        "VALUES (1,'action','open','T','M1')")
    conn.commit()
    assert cli.main(["item", "1", "dismiss"]) == 0
    assert db.connect().execute(
        "SELECT status FROM items WHERE id=1").fetchone()[0] == "dismissed"


def test_run_pipeline_isolates_reminders_failure(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000001@g.us",
                      name="Grupo Core Uno", tier="core")

    def boom(*a, **k):
        raise RuntimeError("TCC denied")

    monkeypatch.setattr(cli.reminders_sync, "sync", boom)

    def run(args, **kw):
        if args[0].endswith("wacli") or args[0] == "wacli":
            if "messages" in args:
                return load_fixture("wacli_messages.json")
            if "chats" in args:
                return load_fixture("wacli_chats.json")
            return ""
        if "claude" in args[0] or args[0] == "claude":
            return load_fixture("classifier_result.json")
        return "{}"

    # reminders_sync blows up but the pipeline must NOT propagate: it continues and returns the default.
    res = cli.run_pipeline(conn, run=run, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert res["reminders"] == {"pushed": 0, "done": 0, "dismissed": 0}


def test_run_pipeline_isolates_deduper_failure(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000001@g.us",
                      name="Grupo Core Uno", tier="core")

    def boom(*a, **k):
        raise RuntimeError("dedup LLM down")

    monkeypatch.setattr(cli.deduper, "resolve", boom)

    def run(args, **kw):
        if args[0].endswith("wacli") or args[0] == "wacli":
            if "messages" in args:
                return load_fixture("wacli_messages.json")
            if "chats" in args:
                return load_fixture("wacli_chats.json")
            return ""
        if "claude" in args[0] or args[0] == "claude":
            return load_fixture("classifier_result.json")
        if args[0].endswith("reminders") or args[0] == "reminders":
            if "show-lists" in args:
                return "Alfredo\n"
            if "show" in args and "--format" in args:
                return "[]"
            return ""
        return "{}"

    # deduper blows up → falls back to inserting the verdicts without dedup, does not crash.
    res = cli.run_pipeline(conn, run=run, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert res["items"] >= 1


def test_main_dedupe_runs(tmp_db, monkeypatch, capsys):
    conn = db.connect()
    db.init_db(conn)
    monkeypatch.setattr(cli.deduper, "dedupe_existing", lambda c, **k: 2)
    monkeypatch.setattr(cli.reminders_sync, "sync",
                        lambda c, **k: {"pushed": 0, "done": 0, "dismissed": 0})
    assert cli.main(["dedupe"]) == 0
    assert "merged=2" in capsys.readouterr().out


def test_main_backfill_refs_runs(tmp_db, monkeypatch, capsys):
    conn = db.connect()
    db.init_db(conn)
    monkeypatch.setattr(cli.backfill, "backfill_refs",
                        lambda c, **k: {"source_ts_filled": 2, "resynced": 3})
    assert cli.main(["backfill-refs"]) == 0
    out = capsys.readouterr().out
    assert "source_ts_filled=2" in out and "resynced=3" in out


def test_backfill_audio_command(tmp_db, monkeypatch, capsys):
    from alfredo import cli, backfill
    monkeypatch.setattr(backfill, "backfill_audio",
                        lambda conn, **kw: {"audios": 2, "items": 1})
    monkeypatch.setattr(cli.reminders_sync, "sync", lambda conn, **kw: {})
    monkeypatch.setattr(cli.calendar_sync, "sync", lambda conn, **kw: {})
    assert cli.main(["backfill-audio", "--days", "14"]) == 0
    assert "audios=2 items=1" in capsys.readouterr().out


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

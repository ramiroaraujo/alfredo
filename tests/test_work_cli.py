from alfredo import cli, db
from alfredo.work.context import work_conn


def test_work_items_lists_open(work_db, capsys):
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    conn.execute("INSERT INTO items (channel_id, kind, status, title, source_ref) "
                 "VALUES (1,'action','open','Review PR 42','D1:1')")
    conn.commit()
    assert cli.main(["work", "items"]) == 0
    assert "Review PR 42" in capsys.readouterr().out


def test_work_channels_filters_by_tier(work_db, capsys):
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="slack:mentions", name="@mentions", tier="core")
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    assert cli.main(["work", "channels", "--tier", "core"]) == 0
    out = capsys.readouterr().out
    assert "@mentions" in out and "DM Bob" not in out


def test_work_run_dispatches_pipeline(work_db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_run_work_pipeline",
                        lambda conn, **k: {"candidates": 3, "items": 1, "new_by_kind": {"action": 1},
                                           "followups": 2, "followups_closed": 1})
    assert cli.main(["work", "run"]) == 0
    out = capsys.readouterr().out
    assert "items_nuevos=1" in out and "seguimientos=2" in out and "cerrados=1" in out


def test_work_run_broad_flag_threads_through(work_db, monkeypatch, capsys):
    seen = {}
    def fake(conn, **k):
        seen.update(k)
        return {"candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0, "followups_closed": 0}
    monkeypatch.setattr(cli, "_run_work_pipeline", fake)
    assert cli.main(["work", "run", "--broad"]) == 0
    assert seen.get("broad") is True


def test_work_run_no_notify_passes_flag(work_db, monkeypatch):
    from alfredo import cli

    seen = {}
    def fake_pipeline(conn, **kw):
        seen.update(kw)
        return {"candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0,
                "followups_closed": 0, "notify": {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}}
    monkeypatch.setattr(cli, "_run_work_pipeline", fake_pipeline)
    assert cli.main(["work", "run", "--no-notify"]) == 0
    assert seen["notify"] is False

    seen.clear()
    assert cli.main(["work", "run"]) == 0
    assert seen["notify"] is True


def test_work_run_prints_answered(work_db, monkeypatch, capsys):
    from alfredo import cli
    monkeypatch.setattr(cli, "_run_work_pipeline", lambda conn, **kw: {
        "candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0, "followups_closed": 0,
        "answered_closed": 3, "notify": {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}})
    assert cli.main(["work", "run"]) == 0
    assert "respondidos=3" in capsys.readouterr().out

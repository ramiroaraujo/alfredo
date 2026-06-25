import json

from alfredo import db, reminders_sync, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="Grupo X", tier="core")
    return conn


def _accion(conn, ref, title, urgency="none"):
    store.apply_verdicts(conn,
        [Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
            channel_name="Grupo X", source_ref=ref, sender="J",
            ts="2026-06-20T10:00:00Z", text="t")],
        [Verdict(source_ref=ref, kind="accion", status="open", title=title,
                 confidence=0.9, urgency=urgency)])
    return conn.execute("SELECT id FROM items WHERE source_ref=?", (ref,)).fetchone()[0]


def make_run(list_json, calls):
    def run(args, **kw):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\n"
        if "show" in args and "--format" in args:
            return list_json
        return ""
    return run


def test_sync_pushes_open_accion(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "Pagar cuota", urgency="high")
    calls = []
    res = reminders_sync.sync(conn, run=make_run("[]", calls))
    assert res["pushed"] == 1
    # se marcó como pusheado
    assert conn.execute("SELECT reminder_synced_at FROM items WHERE id=?",
                        (iid,)).fetchone()[0] is not None
    # el add lleva el marcador y la prioridad
    add = [c for c in calls if "add" in c][0]
    assert f"[alfredo:{iid}]" in add[add.index("--notes") + 1]
    assert add[add.index("--priority") + 1] == "high"


def test_sync_reconcile_completed_marks_done(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    lst = json.dumps([{"externalId": "E1", "isCompleted": True,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    reminders_sync.sync(conn, run=make_run(lst, []))
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "done"


def test_sync_reconcile_deleted_marks_dismissed(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    # lista vacía → el reminder fue borrado
    reminders_sync.sync(conn, run=make_run("[]", []))
    assert conn.execute("SELECT status FROM items WHERE id=?",
                        (iid,)).fetchone()[0] == "dismissed"


def test_sync_backfills_external_id(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    lst = json.dumps([{"externalId": "EXT-7", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    reminders_sync.sync(conn, run=make_run(lst, []))
    row = conn.execute("SELECT status, reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["status"] == "open" and row["reminder_id"] == "EXT-7"


def test_sync_forward_completes_done_item(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    store.mark_item(conn, iid, "done")  # marcado done por CLI
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("complete" in c and "E1" in c for c in calls)


def test_sync_forward_deletes_dismissed_item(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    store.mark_item(conn, iid, "dismissed")  # dismissed por CLI, reminder sigue vivo
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("delete" in c and "E1" in c for c in calls)


def test_sync_reconcile_deleted_no_spurious_delete(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    calls = []
    reminders_sync.sync(conn, run=make_run("[]", calls))  # lista vacía → borrado
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "dismissed"
    assert not any("delete" in c for c in calls)  # no debe llamar delete (el reminder ya no existe)


def test_sync_resync_updated_item_deletes_old_and_recreates(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "Pagar cuota")
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "OLD")
    # update dispara re-sync: synced_at NULL, reminder_id conservado ("OLD")
    store.update_item_fields(conn, iid, title="Pagar cuota marzo", detail=None,
                             due_date=None, due_time=None, urgency="high")
    calls = []
    reminders_sync.sync(conn, run=make_run("[]", calls))
    assert any("delete" in c and "OLD" in c for c in calls)   # borró el viejo
    assert any("add" in c for c in calls)                       # recreó
    row = conn.execute("SELECT reminder_synced_at, reminder_id FROM items WHERE id=?",
                       (iid,)).fetchone()
    assert row["reminder_synced_at"] is not None                 # re-pusheado
    assert row["reminder_id"] is None                            # viejo limpiado


def test_sync_push_deletes_all_duplicate_markers(tmp_db):
    # Regresión: un item en cola de push (synced_at NULL) puede tener varios
    # reminders vivos con su mismo marcador [alfredo:N] (huérfanos de updates
    # previos donde reminder_id quedó NULL). El push debe borrarlos TODOS y
    # recrear exactamente uno, no acumular un duplicado más.
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "Preparar Encuentro", urgency="high")
    lst = json.dumps([
        {"externalId": "DUP1", "isCompleted": False,
         "notes": f"[alfredo:{iid}]", "title": "version vieja"},
        {"externalId": "DUP2", "isCompleted": False,
         "notes": f"[alfredo:{iid}]", "title": "Paideia"},
        {"externalId": "DUP3", "isCompleted": False,
         "notes": f"[alfredo:{iid}]", "title": "Paideia"},
    ])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    for ext in ("DUP1", "DUP2", "DUP3"):
        assert any("delete" in c and ext in c for c in calls), f"falta borrar {ext}"
    assert sum(1 for c in calls if "add" in c) == 1  # recrea exactamente uno


def test_sync_deletes_merged_reminder(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    store.mark_merged(conn, iid, 999)
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("delete" in c and "E1" in c for c in calls)


def test_sync_deletes_merged_reminder_even_when_unsynced(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    # NO se llama mark_reminder_pushed → reminder_synced_at queda NULL,
    # pero el reminder está vivo (update no flusheado antes del merge).
    store.mark_merged(conn, iid, 999)
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("delete" in c and "E1" in c for c in calls)


def test_build_notes_whatsapp_with_ts():
    notes = reminders_sync.build_notes("d", "Grupo X", 5, kind="whatsapp",
                                       source_ts="2026-06-01T01:03:41Z")
    assert "vía Grupo X · 31/05 22:03" in notes   # UTC 01:03 → Buenos Aires (-3) = 31/05 22:03
    assert "[alfredo:5]" in notes


def test_build_notes_whatsapp_without_ts():
    notes = reminders_sync.build_notes("d", "Grupo X", 5, kind="whatsapp", source_ts=None)
    assert "vía Grupo X" in notes
    assert "·" not in notes


def test_build_notes_email_with_msgid(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "gmail_account_index", lambda: "0")
    notes = reminders_sync.build_notes("d", "Colegio", 9, kind="email",
                                       source_ref="abc$def@colegio.example")
    assert "https://mail.google.com/mail/u/0/#search/rfc822msgid:" in notes
    assert "abc%24def%40colegio.example" in notes   # URL-encodeado ($→%24, @→%40)
    assert "[alfredo:9]" in notes


def test_build_notes_email_without_msgid():
    notes = reminders_sync.build_notes("d", "Colegio", 9, kind="email",
                                       source_ref="deadbeef1234")   # sin @ → id interno, no Message-ID
    assert "mail.google.com" not in notes
    assert "vía Colegio" in notes


def test_local_hhmm_invalid_returns_none():
    assert reminders_sync._local_hhmm("") is None
    assert reminders_sync._local_hhmm("no-es-fecha") is None

from alfredo import db, store
from alfredo.sources import slack
from alfredo.work import notifier
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def _ch(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="C9", name="#eng", tier="core")


def _item(conn, ch, *, kind="action", status="open", title="Reply Ana", ref="C9:1.0",
          detail=None, source_ts=None, ext_url=None):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, detail, source_ref, source_ts, ext_url) "
        "VALUES (?,?,?,?,?,?,?,?)", (ch, kind, status, title, detail, ref, source_ts, ext_url))
    conn.commit()
    return cur.lastrowid


# --- message format ---

def test_build_text_full():
    row = {"kind": "action", "title": "Reply Ana", "detail": "re: budget",
           "source_ts": "2024-06-20T14:32:00Z", "channel": "#eng"}
    out = notifier._build_text(row, permalink="https://x/p1")
    assert out.startswith("📋 [action] Reply Ana")
    assert "re: budget" in out
    assert "via #eng · " in out
    assert out.endswith("🔗 https://x/p1")


def test_build_text_omits_detail_time_link():
    row = {"kind": "uncertain", "title": "Maybe?", "detail": None,
           "source_ts": None, "channel": "#eng"}
    out = notifier._build_text(row, permalink=None)
    assert out == "🔎 [review] Maybe?\nvia #eng"


def test_local_hhmm_naive_returns_none():
    assert notifier._local_hhmm("2024-06-20") is None       # date-only / naive → no fake time
    assert notifier._local_hhmm(None) is None


# --- permalink resolution ---

def test_ensure_permalink_reuses_ext_url(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ext_url="https://x/pre")
    row = store.items_to_post(conn)[0]
    http = fake_http({})  # must NOT be called
    assert notifier._ensure_permalink(conn, row, token="t", http=http) == "https://x/pre"
    assert http.calls == []


def test_ensure_permalink_builds_and_caches(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ref="C9:1718900000.000100")
    row = store.items_to_post(conn)[0]
    http = fake_http({"chat.getPermalink": {"ok": True, "permalink": "https://x/built"}})
    url = notifier._ensure_permalink(conn, row, token="t", http=http)
    assert url == "https://x/built"
    assert http.calls[0][1] == {"channel": "C9", "message_ts": "1718900000.000100"}
    assert conn.execute("SELECT ext_url FROM items WHERE id=?", (iid,)).fetchone()[0] == "https://x/built"


# --- reconcile reactions ---

def _reactions_http(reactions):
    return fake_http({"reactions.get": {"ok": True, "type": "message",
                                        "message": {"reactions": reactions}}})


def test_reconcile_check_marks_done(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (1, 0)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "done"


def test_reconcile_x_marks_dismissed(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "x", "users": ["U_TEST"], "count": 1}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (0, 1)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "dismissed"


def test_reconcile_check_beats_x(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "x", "users": ["U_TEST"]},
                            {"name": "white_check_mark", "users": ["U_TEST"]}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (1, 0)


def test_reconcile_ignores_other_user_and_none(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "white_check_mark", "users": ["U_SOMEONE_ELSE"]}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (0, 0)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "open"


# --- annotate closed ---

def test_annotate_closed_updates_once(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, status="done", title="Reply Ana")
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = fake_http({"chat.update": {"ok": True, "ts": "9.9"}})
    assert notifier.annotate_closed(conn, token="t", http=http) == 1
    assert "~Reply Ana~" in http.calls[0][1]["text"]
    assert http.calls[0][1]["text"].startswith("✅")
    assert notifier.annotate_closed(conn, token="t", http=http) == 0   # already annotated, no 2nd call
    assert len(http.calls) == 1


# --- post new ---

def test_post_new_posts_once_and_marks(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ext_url="https://x/p1")
    http = fake_http({"chat.postMessage": {"ok": True, "ts": "555.0"}})
    assert notifier.post_new(conn, "D1", token="t", http=http, self_id="U_TEST") == 1
    row = conn.execute("SELECT dm_channel, dm_ts FROM items WHERE id=?", (iid,)).fetchone()
    assert row["dm_channel"] == "D1" and row["dm_ts"] == "555.0"
    assert notifier.post_new(conn, "D1", token="t", http=http, self_id="U_TEST") == 0  # nothing left


# --- orchestration ---

def test_notify_work_end_to_end(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch, ext_url="https://x/p1")
    http = fake_http({
        "conversations.open": {"ok": True, "channel": {"id": "D1"}},
        "chat.postMessage": {"ok": True, "ts": "555.0"},
    })
    res = notifier.notify_work(conn, token="t", http=http)
    assert res == {"posted": 1, "done": 0, "dismissed": 0, "annotated": 0}


def test_notify_work_survives_resolve_failure(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")  # already-posted open item to reconcile
    http = fake_http({
        "reactions.get": {"ok": True, "type": "message",
                          "message": {"reactions": [{"name": "white_check_mark", "users": ["U_TEST"]}]}},
        "chat.update": {"ok": True, "ts": "9.9"},                        # reconcile→done then gets annotated
        "conversations.open": {"ok": False, "error": "user_not_found"},  # posting will fail
    })
    res = notifier.notify_work(conn, token="t", http=http)
    assert res["done"] == 1 and res["posted"] == 0   # reconcile counted; posting skipped, no crash

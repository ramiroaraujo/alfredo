from alfredo import db
from alfredo.work import answered
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def _ch(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Mehdi", tier="watch")


def _item(conn, ch, *, kind="action", status="open", title="Tell Mehdi where X lives",
          ref="D1:100.0", excerpt="where do i find X?"):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, source_ref, source_excerpt) "
        "VALUES (?,?,?,?,?,?)", (ch, kind, status, title, ref, excerpt))
    conn.commit()
    return cur.lastrowid


# fetch_conversation_tail calls conversations.replies then conversations.history.
def _tail_http(replies_msgs, history_msgs, users=None):
    resp = {
        "conversations.replies": {"ok": True, "messages": replies_msgs},
        "conversations.history": {"ok": True, "messages": history_msgs},
    }
    if users is not None:
        resp["users.info"] = {"ok": True, "user": users}
    return fake_http(resp)


def test_collect_builds_unit_when_ramiro_replied(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    # history (newest-first) has Ramiro's reply after the ask; replies = just the parent (no thread)
    http = _tail_http(
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[{"ts": "101.0", "user": "U_TEST", "text": "It's in the DesiredTreatment table"}],
    )
    units = answered.collect_answered_candidates(conn, token="t", http=http)
    assert len(units) == 1
    u = units[0]
    assert u.item_id == iid and u.ref == str(iid) and u.channel_id == "D1" and u.ask_ts == "100.0"
    assert "DesiredTreatment" in u.transcript        # Ramiro's reply is captured
    assert "where do i find X?" in u.transcript       # the ask is the first line


def test_collect_skips_when_ramiro_never_replied(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch)
    http = _tail_http(
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[{"ts": "102.0", "user": "U_OTHER", "text": "any update?"}],  # only the asker
    )
    assert answered.collect_answered_candidates(conn, token="t", http=http) == []


def test_collect_includes_stale_item_without_own_reply(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    # Ramiro never replied, but the thread shows someone else concluding the ask
    http = _tail_http(
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[{"ts": "102.0", "user": "U_OTHER2", "text": "found it myself, all set"}],
        users={"real_name": "Sam"},
    )
    units = answered.collect_answered_candidates(conn, token="t", http=http,
                                                 no_reply_ok_ids={iid})
    assert len(units) == 1 and "all set" in units[0].transcript


def test_collect_skips_stale_item_with_silent_thread(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    http = _tail_http(   # nobody said anything after the ask → nothing to judge
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[],
    )
    assert answered.collect_answered_candidates(conn, token="t", http=http,
                                                no_reply_ok_ids={iid}) == []


def test_collect_ignores_seguimiento_and_closed_and_no_colon(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch, kind="followup", ref="D1:200.0")          # wrong direction
    _item(conn, ch, kind="action", status="done", ref="D1:201.0")  # closed
    _item(conn, ch, kind="action", ref="noColonKey")             # not a channel:ts ref
    http = _tail_http(replies_msgs=[], history_msgs=[{"ts": "9.0", "user": "U_TEST", "text": "hi"}])
    assert answered.collect_answered_candidates(conn, token="t", http=http) == []


def test_rows_to_answered_filters_bad_refs():
    rows = [{"ref": "42", "resolved": True, "reason": "answered"},
            {"resolved": True},                 # no ref → skipped
            {"ref": "notanint", "resolved": True}]  # non-int ref → skipped
    out = answered._rows_to_answered(rows)
    assert len(out) == 1 and out[0].item_id == 42 and out[0].resolved is True


def test_classify_answered_maps_resolved(work_db):
    units = [answered.AnsweredUnit(item_id=7, ref="7", channel_id="D1", ask_ts="100.0",
                                   ask_text="where do i find X?", transcript="Them: ...\nRamiro: ...")]
    captured = {}
    def fake_run(args, **kw):
        captured["args"] = args
        return '{"type":"result","is_error":false,"result":"[{\\"ref\\":\\"7\\",\\"resolved\\":true,\\"reason\\":\\"pointed to the table\\"}]"}'
    out = answered.classify_answered(units, today="2026-06-25", run=fake_run, model="claude-opus-4-8")
    assert len(out) == 1 and out[0].item_id == 7 and out[0].resolved is True
    assert "--model" in captured["args"] and "claude-opus-4-8" in captured["args"]


from alfredo import store


def test_reconcile_answered_closes_open_only(work_db):
    conn = work_conn()
    ch = _ch(conn)
    a = _item(conn, ch, kind="action", ref="D1:300.0")
    b = _item(conn, ch, kind="action", status="done", ref="D1:301.0")
    closed = store.reconcile_answered(conn, [a, b, 9999])  # b already done, 9999 missing
    assert closed == 1
    assert conn.execute("SELECT status FROM items WHERE id=?", (a,)).fetchone()[0] == "done"

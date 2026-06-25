from alfredo import db, store
from alfredo.sources import slack
from alfredo.work.context import work_conn
from alfredo.work.followup import FollowupUnit, FollowupVerdict


def _unit(conv_key, who_text="ask", permalink="https://x/p1"):
    return FollowupUnit(channel_id=conv_key, channel_name="eng", conv_key=conv_key,
                        ask_ts="1718900100.000200", ask_text=who_text,
                        transcript="t", permalink=permalink)


def _v(conv_key, awaiting, who="Toni", topic="approval", urgency="high"):
    return FollowupVerdict(conv_key=conv_key, awaiting=awaiting, who=who, topic=topic,
                           urgency=urgency, reason="r")


def test_upsert_followups_creates_open_seguimiento_with_link(work_db):
    conn = work_conn()
    res = store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])
    assert res["upserted"] == 1
    row = conn.execute("SELECT kind, status, title, who, urgency, ext_url, source_ref "
                       "FROM items").fetchone()
    assert row["kind"] == "seguimiento" and row["status"] == "open"
    assert row["title"] == "Follow up with Toni re: approval"
    assert row["who"] == "Toni" and row["urgency"] == "high"
    assert row["ext_url"] == "https://x/p1" and row["source_ref"] == "C9"


def test_upsert_followups_is_idempotent_one_per_conversation(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9", permalink="https://x/p1")], [_v("C9", True)])
    store.upsert_followups(conn, [_unit("C9", permalink="https://x/p2")],
                           [_v("C9", True, urgency="medium")])
    rows = conn.execute("SELECT urgency, ext_url FROM items WHERE source_ref='C9'").fetchall()
    assert len(rows) == 1                      # one per conversation
    assert rows[0]["urgency"] == "medium" and rows[0]["ext_url"] == "https://x/p2"   # refreshed


def test_upsert_skips_non_awaiting(work_db):
    conn = work_conn()
    res = store.upsert_followups(conn, [_unit("D1")], [_v("D1", False)])
    assert res["upserted"] == 0
    assert conn.execute("SELECT count(*) c FROM items").fetchone()["c"] == 0


def test_reconcile_closes_followups_no_longer_awaiting(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9"), _unit("D1")], [_v("C9", True), _v("D1", True)])
    closed = store.reconcile_followups(conn, awaiting_keys={"C9"})    # D1 answered now
    assert closed == 1
    statuses = dict(conn.execute("SELECT source_ref, status FROM items").fetchall())
    assert statuses["C9"] == "open" and statuses["D1"] == "done"


def test_reconcile_reopen_then_close_cycle(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])
    store.reconcile_followups(conn, awaiting_keys=set())             # answered → done
    assert conn.execute("SELECT status FROM items WHERE source_ref='C9'").fetchone()[0] == "done"
    store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])    # he re-asks → re-open
    assert conn.execute("SELECT status FROM items WHERE source_ref='C9'").fetchone()[0] == "open"

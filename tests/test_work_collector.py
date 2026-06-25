# tests/test_work_collector.py
from datetime import datetime, timedelta, timezone

from alfredo import db
from alfredo.sources import slack
from alfredo.sources.slack import MENTIONS_EXT_ID
from alfredo.work import collector as work_collector
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def test_collect_work_discovers_then_collects(work_db):
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U_BOB"}]},
        "users.info": {"ok": True, "user": {"real_name": "Bob"}},
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "need your sign-off"}]},
        "search.messages": {"ok": True, "messages": {"matches": [
            {"ts": "1718900400.000100", "text": "<@U_TEST> ship it?", "username": "alice",
             "channel": {"id": "C9", "name": "eng"}}]}},
    })
    cands = work_collector.collect_work(
        conn, token="t", http=http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    refs = {c.source_ref for c in cands}
    assert "D1:1718900100.000200" in refs        # DM history
    assert "C9:1718900400.000100" in refs         # mention
    # search query used a date floor (seed window), not an epoch
    search_query = next(p["query"] for (m, p, _t) in http.calls if m == "search.messages")
    assert "after:2024-05" in search_query


def test_collect_work_mentions_watermark_overlaps_one_day(work_db):
    """A watermark on the mentions channel must search from the day BEFORE it, so a
    mention arriving later on the SAME calendar day as the watermark is not skipped
    (search.messages after: is day-exclusive). The UNIQUE constraint dedups re-fetches."""
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": []},
        "search.messages": {"ok": True, "messages": {"matches": [
            {"ts": "1718900400.000100", "text": "<@U_TEST> ship it?", "username": "alice",
             "channel": {"id": "C9", "name": "eng"}}]}},
    })
    # Register the mentions channel and set a watermark on its last_ts.
    db.upsert_channel(conn, kind="slack", ext_id=MENTIONS_EXT_ID, name="@mentions", tier="core")
    db.set_watermark(conn, MENTIONS_EXT_ID, "2024-06-20T16:20:00Z", "C9:1718900000.000000")

    work_collector.collect_work(
        conn, token="t", http=http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))

    search_query = next(p["query"] for (m, p, _t) in http.calls if m == "search.messages")
    # one-day overlap: day BEFORE the watermark day (2024-06-20), not the watermark day
    assert "after:2024-06-19" in search_query


def test_collect_work_skips_inaccessible_channel(work_db):
    # One DM's history is inaccessible (e.g. the Slackbot DM → channel_not_found);
    # it must be skipped, NOT abort the whole sweep — the other DM still collected.
    conn = work_conn()
    calls = []

    def http(method, params, token):
        calls.append((method, params, token))
        if method == "conversations.list":
            return {"ok": True, "channels": [
                {"id": "D_BAD", "is_im": True, "user": "USLACKBOT"},
                {"id": "D_GOOD", "is_im": True, "user": "U_BOB"}]}
        if method == "users.info":
            return {"ok": True, "user": {"real_name": "Bob"}}
        if method == "search.messages":
            return {"ok": True, "messages": {"matches": []}}
        if method == "conversations.history":
            if params.get("channel") == "D_BAD":
                return {"ok": False, "error": "channel_not_found"}
            return {"ok": True, "messages": [
                {"user": "U_BOB", "ts": "1718900100.000200", "text": "need your sign-off"}]}
        raise AssertionError(f"unexpected method {method}")

    cands = work_collector.collect_work(
        conn, token="t", http=http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    refs = {c.source_ref for c in cands}
    assert "D_GOOD:1718900100.000200" in refs   # good channel still collected
    # the bad channel was skipped, not fatal — collect_work returned normally


def test_collect_work_skips_synthetic_followups_channel(work_db):
    # The synthetic slack:followups channel (v2-2) is not a real Slack conversation;
    # the incoming collector must NOT call conversations.history on it.
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id=slack.FOLLOWUPS_EXT_ID, name="@followups", tier="core")
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    history_channels = []
    def http(method, params, token):
        if method == "conversations.list":
            return {"ok": True, "channels": []}
        if method == "users.info":
            return {"ok": True, "user": {"real_name": "Bob"}}
        if method == "search.messages":
            return {"ok": True, "messages": {"matches": []}}
        if method == "conversations.history":
            history_channels.append(params.get("channel"))
            return {"ok": True, "messages": [
                {"user": "U_BOB", "ts": "1718900100.000200", "text": "ping"}]}
        raise AssertionError(method)
    cands = work_collector.collect_work(
        conn, token="t", http=http, now=datetime(2024, 6, 21, tzinfo=timezone.utc), seed_days=7)
    assert slack.FOLLOWUPS_EXT_ID not in history_channels   # never queried as history
    assert "D1" in history_channels                          # real DM still collected


def test_collect_work_broad_ignores_watermark(work_db):
    # With broad=True, a channel that HAS a watermark must still be read from the seed floor
    # (full re-read), not from the watermark — captured via the conversations.history `oldest`.
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    db.set_watermark(conn, "D1", "2024-06-20T16:20:00Z", "D1:1718900000.000000")
    seen = {}
    def http(method, params, token):
        if method == "conversations.list":
            return {"ok": True, "channels": []}          # discovery: no new channels
        if method == "search.messages":
            return {"ok": True, "messages": {"matches": []}}   # mentions pseudo-channel: nothing
        if method == "conversations.history":
            seen["oldest"] = params.get("oldest")
            return {"ok": True, "messages": []}
        raise AssertionError(method)
    now = datetime(2024, 6, 21, tzinfo=timezone.utc)
    work_collector.collect_work(conn, token="t", http=http, now=now, seed_days=7, broad=True)
    # seed floor = now - 7d = 2024-06-14; its epoch, NOT the 2024-06-20 watermark.
    expected_floor = str((now - timedelta(days=7)).timestamp())
    assert seen["oldest"] == expected_floor

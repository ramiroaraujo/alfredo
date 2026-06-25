# tests/test_slack_source.py
import pytest
from alfredo.sources import slack


def fake_http(responses):
    """responses: dict method -> dict. Returns a (method, params, token) caller."""
    calls = []

    def http(method, params, token):
        calls.append((method, params, token))
        return responses[method]

    http.calls = calls
    return http


def test_slack_call_ok_returns_payload():
    http = fake_http({"auth.test": {"ok": True, "user_id": "U_TEST"}})
    out = slack.slack_call("auth.test", {}, token="t", http=http)
    assert out["user_id"] == "U_TEST"
    assert http.calls[0] == ("auth.test", {}, "t")


def test_slack_call_raises_on_error():
    http = fake_http({"conversations.history": {"ok": False, "error": "not_in_channel"}})
    with pytest.raises(slack.SlackError) as e:
        slack.slack_call("conversations.history", {"channel": "C1"}, token="t", http=http)
    assert "not_in_channel" in str(e.value)


def test_ts_roundtrip():
    rfc = slack._ts_to_rfc3339("1718900000.000100")
    assert rfc.endswith("Z") and rfc.startswith("2024-")
    assert slack._rfc3339_to_epoch(rfc).startswith("1718900000")


from alfredo import db


def test_discover_registers_dms_and_mentions(work_db):
    from alfredo.work.context import work_conn
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [
            {"id": "D1", "is_im": True, "user": "U_BOB"},
            {"id": "G1", "is_mpim": True, "name": "mpdm-ramiro--bob-1"},
        ]},
        "users.info": {"ok": True, "user": {"real_name": "Bob Builder"}},
    })
    new = slack.discover_slack_conversations(conn, token="t", http=http)
    assert set(new) == {"D1", "G1"}
    chans = {r["ext_id"]: r for r in db.channels_by_tier(conn, ["core", "watch"])}
    assert chans["slack:mentions"]["tier"] == "core"
    assert chans["D1"]["tier"] == "watch" and "Bob Builder" in chans["D1"]["name"]
    assert chans["G1"]["tier"] == "watch"
    # idempotent: a second run registers nothing new
    assert slack.discover_slack_conversations(conn, token="t", http=http) == []


def test_collect_history_parses_and_tags_self():
    http = fake_http({
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "can you review my PR?"},
            {"user": "U_TEST", "ts": "1718900200.000300", "text": "on it"},
            {"subtype": "channel_join", "user": "U_BOB", "ts": "1718900050.0", "text": "joined"},
            {"user": "U_BOB", "ts": "1718900300.000400", "text": "   "},
        ]},
        "users.info": {"ok": True, "user": {"real_name": "Bob Builder"}},
    })
    cands = slack.collect_slack_history(
        "D1", "DM Bob", token="t", http=http, oldest="1718900000",
        self_user_id="U_TEST", names={})
    by = {c.source_ref: c for c in cands}
    assert set(by) == {"D1:1718900100.000200", "D1:1718900200.000300"}  # subtype + blank dropped
    assert by["D1:1718900100.000200"].sender == "Bob Builder"
    assert by["D1:1718900200.000300"].sender == "Ramiro (vos)"          # SELF_SENDER
    assert by["D1:1718900100.000200"].ts.startswith("2024-") and by["D1:1718900100.000200"].ts.endswith("Z")
    # oldest forwarded to the API
    assert http.calls[0][1]["oldest"] == "1718900000"


def test_collect_mentions_builds_query_and_candidates():
    http = fake_http({"search.messages": {"ok": True, "messages": {"matches": [
        {"ts": "1718900400.000100", "text": "<@U_TEST> can you deploy this?",
         "username": "alice", "channel": {"id": "C9", "name": "eng-releases"}},
        {"ts": "1718900500.000100", "text": "  ", "channel": {"id": "C9", "name": "eng-releases"}},
    ]}}})
    cands = slack.collect_slack_mentions(user_id="U_TEST", token="t", http=http, after_date="2024-06-01")
    assert [c.source_ref for c in cands] == ["C9:1718900400.000100"]   # blank dropped
    c = cands[0]
    assert c.channel_ext_id == "slack:mentions"
    assert "eng-releases" in c.text and "deploy" in c.text
    q = http.calls[0][1]["query"]
    assert "<@U_TEST>" in q and "after:2024-06-01" in q


def test_search_sent_messages_builds_from_query():
    http = fake_http({"search.messages": {"ok": True, "messages": {"matches": [
        {"ts": "1718900100.000200", "text": "did you get compliance approval?",
         "channel": {"id": "C9", "name": "eng"}}]}}})
    out = slack.search_sent_messages(user_id="U_TEST", token="t", http=http,
                                     after_date="2024-06-07")
    assert out[0]["channel"]["id"] == "C9"
    q = http.calls[0][1]["query"]
    assert "from:<@U_TEST>" in q and "after:2024-06-07" in q


def test_fetch_conversation_tail_merges_thread_and_history_after_ask():
    # replies returns the thread (his ask + one reply); history returns a later top-level msg.
    def http(method, params, token):
        if method == "conversations.replies":
            return {"ok": True, "messages": [
                {"ts": "1718900100.000200", "user": "U_TEST", "text": "ping?"},
                {"ts": "1718900150.000300", "user": "U_BOB", "text": "looking"}]}
        if method == "conversations.history":
            return {"ok": True, "messages": [   # history is newest-first
                {"ts": "1718900200.000400", "user": "U_BOB", "text": "done"}]}
        raise AssertionError(method)
    tail = slack.fetch_conversation_tail("C9", "1718900100.000200", token="t", http=http)
    texts = [m["text"] for m in tail]
    assert "ping?" not in texts                 # his ask excluded
    assert texts == ["looking", "done"]          # thread reply then later top-level, oldest-first


def test_fetch_conversation_tail_tolerates_no_thread():
    # A non-threaded message: conversations.replies errors (thread_not_found) → ignored;
    # only history tail is used.
    def http(method, params, token):
        if method == "conversations.replies":
            return {"ok": False, "error": "thread_not_found"}
        if method == "conversations.history":
            return {"ok": True, "messages": [{"ts": "1718900200.0", "user": "U_BOB", "text": "ok"}]}
        raise AssertionError(method)
    tail = slack.fetch_conversation_tail("D1", "1718900100.0", token="t", http=http)
    assert [m["text"] for m in tail] == ["ok"]


def test_get_permalink_returns_url():
    http = fake_http({"chat.getPermalink": {"ok": True,
        "permalink": "https://x.slack.com/archives/C9/p1718900100000200"}})
    url = slack.get_permalink("C9", "1718900100.000200", token="t", http=http)
    assert url == "https://x.slack.com/archives/C9/p1718900100000200"
    assert http.calls[0][1] == {"channel": "C9", "message_ts": "1718900100.000200"}


def test_search_all_pages_follows_paging():
    # search.messages returns paging.pages=2; the helper must fetch both pages.
    def http(method, params, token):
        assert method == "search.messages"
        page = params["page"]
        return {"ok": True, "messages": {
            "paging": {"pages": 2, "page": page},
            "matches": [{"ts": f"{page}.0", "text": f"m{page}", "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("from:<@U1>", token="t", http=http)
    assert [m["ts"] for m in out] == ["1.0", "2.0"]    # both pages collected, in order


def test_search_all_pages_single_page_when_no_paging():
    # A response without messages.paging is treated as a single page (one call).
    calls = []
    def http(method, params, token):
        calls.append(params["page"])
        return {"ok": True, "messages": {"matches": [{"ts": "1.0", "text": "x",
                                                      "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("q", token="t", http=http)
    assert calls == [1] and len(out) == 1              # stopped after page 1


def test_search_all_pages_caps_and_logs(capsys):
    # paging.pages huge → bounded at _SEARCH_MAX_PAGES, with a truncation log.
    def http(method, params, token):
        return {"ok": True, "messages": {"paging": {"pages": 999, "page": params["page"]},
                                         "matches": [{"ts": f"{params['page']}.0", "text": "x",
                                                      "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("q", token="t", http=http)
    assert len(out) == slack._SEARCH_MAX_PAGES
    assert "trunc" in capsys.readouterr().err.lower()


def test_search_sent_messages_paginates():
    def http(method, params, token):
        page = params["page"]
        return {"ok": True, "messages": {"paging": {"pages": 2, "page": page},
            "matches": [{"ts": f"{page}.1", "text": "ask", "channel": {"id": "C9"}}]}}
    out = slack.search_sent_messages(user_id="U_TEST", token="t", http=http, after_date="2024-06-07")
    assert [m["ts"] for m in out] == ["1.1", "2.1"]


def test_resolve_self_dm_returns_channel_id():
    http = fake_http({"conversations.open": {"ok": True, "channel": {"id": "D1"}}})
    assert slack.resolve_self_dm(user_id="U_TEST", token="t", http=http) == "D1"
    assert http.calls[0] == ("conversations.open", {"users": "U_TEST"}, "t")


def test_post_message_returns_ts_and_disables_unfurl():
    http = fake_http({"chat.postMessage": {"ok": True, "ts": "111.222"}})
    ts = slack.post_message("D1", "hello", token="t", http=http)
    assert ts == "111.222"
    method, params, _ = http.calls[0]
    assert method == "chat.postMessage"
    assert params["channel"] == "D1" and params["text"] == "hello"
    assert params["unfurl_links"] == "false" and params["unfurl_media"] == "false"


def test_get_reactions_parses_list():
    http = fake_http({"reactions.get": {"ok": True, "type": "message",
        "message": {"reactions": [{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}]}}})
    out = slack.get_reactions("D1", "111.222", token="t", http=http)
    assert out == [{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}]
    # pin the request params: the ts→timestamp key rename + full=true must not drift
    assert http.calls[0] == ("reactions.get", {"channel": "D1", "timestamp": "111.222", "full": "true"}, "t")


def test_get_reactions_empty_when_no_reactions_key():
    http = fake_http({"reactions.get": {"ok": True, "type": "message", "message": {}}})
    assert slack.get_reactions("D1", "111.222", token="t", http=http) == []


def test_update_message_sends_payload():
    http = fake_http({"chat.update": {"ok": True, "ts": "111.222"}})
    slack.update_message("D1", "111.222", "~done~", token="t", http=http)
    assert http.calls[0] == ("chat.update", {"channel": "D1", "ts": "111.222", "text": "~done~"}, "t")

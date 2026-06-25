from datetime import datetime, timezone

from alfredo.work import followup
from alfredo.work.context import work_conn


def _http(method, params, token):
    if method == "search.messages":
        return {"ok": True, "messages": {"matches": [
            {"ts": "1718900100.000200", "text": "did you get compliance approval?",
             "channel": {"id": "C9", "name": "eng"}}]}}
    if method == "conversations.replies":
        return {"ok": False, "error": "thread_not_found"}
    if method == "conversations.history":
        return {"ok": True, "messages": [
            {"ts": "1718900300.000100", "user": "U_BOB", "text": "Perfect"}]}
    if method == "users.info":
        return {"ok": True, "user": {"real_name": "Toni"}}
    if method == "chat.getPermalink":
        return {"ok": True, "permalink": "https://x.slack.com/archives/C9/p1718900100000200"}
    raise AssertionError(method)


def test_collect_followups_builds_unit_with_transcript_and_permalink(work_db):
    conn = work_conn()
    units = followup.collect_followups(
        conn, token="t", http=_http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    assert len(units) == 1
    u = units[0]
    assert u.conv_key == "C9"
    assert u.ask_text == "did you get compliance approval?"
    assert u.permalink.endswith("p1718900100000200")
    assert u.transcript.startswith("Ramiro: did you get compliance approval?")
    assert "Toni: Perfect" in u.transcript     # counterparty reply resolved to a name


import json
from alfredo.work.followup import FollowupUnit


def _unit(conv_key, transcript):
    return FollowupUnit(channel_id=conv_key, channel_name="eng", conv_key=conv_key,
                        ask_ts="1718900100.000200", ask_text="ask", transcript=transcript,
                        permalink="https://x/p1")


def test_classify_followups_maps_awaiting_rows():
    def run(args, **kw):
        return json.dumps({"is_error": False, "result": json.dumps([
            {"ref": "C9", "awaiting": True, "who": "Toni", "topic": "compliance approval",
             "urgency": "high", "reason": "non-answer 'Perfect'"}])})
    out = followup.classify_followups([_unit("C9", "Ramiro: ask\nToni: Perfect")],
                                      today="2026-06-21", run=run)
    assert len(out) == 1
    v = out[0]
    assert v.conv_key == "C9" and v.awaiting is True
    assert v.who == "Toni" and v.topic == "compliance approval" and v.urgency == "high"


def test_classify_followups_normalizes_bad_urgency_and_false():
    def run(args, **kw):
        return json.dumps({"is_error": False, "result": json.dumps([
            {"ref": "D1", "awaiting": False, "who": None, "topic": None,
             "urgency": "URGENT", "reason": "answered"}])})
    out = followup.classify_followups([_unit("D1", "Ramiro: ask\nBob: here is the answer")],
                                      today="2026-06-21", run=run)
    assert out[0].awaiting is False and out[0].urgency == "none"   # bad urgency → none


def test_classify_followups_skips_row_without_ref():
    def run(args, **kw):
        rows = [{"awaiting": True, "who": "X"},                       # no ref → skipped
                {"ref": "C9", "awaiting": True, "who": "Toni", "topic": "t", "urgency": "high"}]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})
    out = followup.classify_followups([_unit("C9", "Ramiro: ask")], today="2026-06-21", run=run)
    assert [v.conv_key for v in out] == ["C9"]

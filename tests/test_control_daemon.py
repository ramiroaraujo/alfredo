import json

from alfredo import config
from alfredo.control import daemon, state


def _envelope(result):
    return json.dumps({"is_error": False, "result": result, "session_id": "S"})


def test_select_commands_filters_prefix_and_boundary():
    msgs = [
        {"MsgID": "A", "FromMe": True, "Text": ". hola", "Timestamp": "t1"},
        {"MsgID": "B", "FromMe": True, "Text": "comprar pan", "Timestamp": "t2"},   # note
        {"MsgID": "C", "FromMe": True, "Text": "⏳ trabajando", "Timestamp": "t3"},  # ack
        {"MsgID": "D", "FromMe": True, "Text": ". items", "Timestamp": "t4"},
    ]
    got = daemon.select_commands(msgs, last_msg_id=None, prefix=".")
    assert [m["MsgID"] for m in got] == ["A", "D"]


def test_select_commands_skips_boundary_repeat():
    msgs = [{"MsgID": "A", "FromMe": True, "Text": ". hola", "Timestamp": "t1"}]
    assert daemon.select_commands(msgs, last_msg_id="A", prefix=".") == []


def test_poll_once_runs_command_and_replies(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {
        "own_jid": "5490000000000@s.whatsapp.net", "control": {"ack": False}})
    # Seed a cursor so we exercise the normal dispatch path, not the first-start seed.
    state.write_cursor("2026-07-14T09:59:00Z", "PREV")
    # wacli sync (returns ""), then messages list, then claude turn.
    page = json.dumps({"data": {"messages": [
        {"MsgID": "A", "FromMe": True, "Text": ". what is 6*7?", "Timestamp": "2026-07-14T10:00:00Z"}]}})
    def run(args, **kw):
        if args[1:3] == ["messages", "list"]:
            return page
        if args[0] == config.CLAUDE_BIN:
            return _envelope("42")
        return ""   # wacli sync
    sent = []
    n = daemon.poll_once(run=run, now="2026-07-14T10:00:01Z", send=sent.append)
    assert n == 1
    assert "42" in sent[-1]
    assert state.read_cursor()[1] == "A"   # cursor advanced to the command


def test_poll_once_first_start_seeds_cursor_and_dispatches_nothing(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {
        "own_jid": "5490000000000@s.whatsapp.net", "control": {"ack": False}})
    calls = []
    def run(args, **kw):
        calls.append(args)
        return ""   # wacli sync returns ""; list must not be called this cycle
    sent = []
    n = daemon.poll_once(run=run, now="2026-07-14T10:00:00Z", send=sent.append)
    assert n == 0
    assert state.read_cursor() == ("2026-07-14T10:00:00Z", "")
    assert sent == []
    assert not any(a[1:3] == ["messages", "list"] for a in calls)  # no history scan


def test_handle_reset_is_builtin(tmp_db, monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {}})
    state.write_session("OLD", now="2026-07-14T09:00:00Z")
    called = []
    def run(args, **kw):
        called.append(args); return _envelope("x")
    sent = []
    daemon.handle_command("/reset", run=run, now="2026-07-14T10:00:00Z", send=sent.append)
    assert state.read_session() is None
    assert called == []                    # built-in: claude NOT invoked
    assert "🔄" in sent[-1]

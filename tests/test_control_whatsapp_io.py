import json

from alfredo import config
from alfredo.control import whatsapp_io


def _fake_run(script):
    """script: list of stdout strings, returned in order per call. Records args."""
    calls = []
    def run(args, **kw):
        calls.append(args)
        return script[min(len(calls) - 1, len(script) - 1)]
    run.calls = calls
    return run


def test_send_self_builds_wacli_command_and_returns_id(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"success": True, "data": {"id": "MID1", "sent": True}})])
    mid = whatsapp_io.send_self("hola", run=run)
    assert mid == "MID1"
    args = run.calls[0]
    assert args[:3] == [config.WACLI_BIN, "send", "text"]
    assert "--to" in args and "5490000000000@s.whatsapp.net" in args
    assert "--message" in args and "hola" in args
    assert "--json" in args


def test_send_self_returns_none_when_no_id(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"success": True, "data": {}})])
    assert whatsapp_io.send_self("hola", run=run) is None


def test_list_self_messages_returns_raw_dicts(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    page = json.dumps({"data": {"messages": [
        {"MsgID": "A", "Timestamp": "2026-07-14T10:00:00Z", "FromMe": True, "Text": ". hi"},
    ]}})
    run = _fake_run([page])
    msgs = whatsapp_io.list_self_messages("2026-07-14T09:00:00Z", run=run)
    assert msgs == [{"MsgID": "A", "Timestamp": "2026-07-14T10:00:00Z", "FromMe": True, "Text": ". hi"}]
    args = run.calls[0]
    assert args[:3] == [config.WACLI_BIN, "messages", "list"]
    assert "--after" in args and "2026-07-14T09:00:00Z" in args


def test_list_self_messages_handles_null_payload(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    run = _fake_run([json.dumps({"data": {"messages": None}})])
    assert whatsapp_io.list_self_messages(None, run=run) == []


def test_list_self_messages_paginates_and_dedups(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"own_jid": "5490000000000@s.whatsapp.net"})
    page1 = json.dumps({"data": {"messages": [
        {"MsgID": "A", "Timestamp": "2026-07-14T10:00:00Z", "FromMe": True, "Text": "a"},
        {"MsgID": "B", "Timestamp": "2026-07-14T10:00:01Z", "FromMe": True, "Text": "b"},
    ]}})
    page2 = json.dumps({"data": {"messages": [
        {"MsgID": "B", "Timestamp": "2026-07-14T10:00:01Z", "FromMe": True, "Text": "b"},
        {"MsgID": "C", "Timestamp": "2026-07-14T10:00:02Z", "FromMe": True, "Text": "c"},
    ]}})
    pages = [page1, page2]
    def run(args, **kw):
        return pages.pop(0) if pages else json.dumps({"data": {"messages": []}})
    msgs = whatsapp_io.list_self_messages(None, run=run, limit=2)
    assert [m["MsgID"] for m in msgs] == ["A", "B", "C"]

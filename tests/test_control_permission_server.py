import json

from alfredo.control import permission_server


def test_make_poll_skips_until_after_confirm_and_returns_answer(monkeypatch):
    # After the anchor: our own "⚠️" confirm (MsgID CID), then the user's "sí".
    seq = [
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ Write config — sí/no",
         "Timestamp": "2026-07-14T10:00:01Z"},
        {"MsgID": "U", "FromMe": True, "Text": "sí", "Timestamp": "2026-07-14T10:00:05Z"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    poll = permission_server._make_poll("CID")
    msg = poll()
    assert msg is not None and msg["Text"] == "sí"


def test_make_poll_ignores_messages_before_confirm(monkeypatch):
    # A pre-existing note BEFORE the confirm must not be mistaken for the answer.
    seq = [
        {"MsgID": "OLD", "FromMe": True, "Text": "comprar pan", "Timestamp": "2026-07-14T09:59:59Z"},
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ …", "Timestamp": "2026-07-14T10:00:01Z"},
        {"MsgID": "U", "FromMe": True, "Text": "no", "Timestamp": "2026-07-14T10:00:05Z"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    assert permission_server._make_poll("CID")()["Text"] == "no"


def test_confirm_impl_denies_and_returns_json(monkeypatch):
    monkeypatch.setattr(permission_server.whatsapp_io, "send_self", lambda t, **kw: "CID")
    seq = [
        {"MsgID": "CID", "FromMe": True, "Text": "⚠️ Bash rm x — sí/no", "Timestamp": "t1"},
        {"MsgID": "U", "FromMe": True, "Text": "no", "Timestamp": "t2"},
    ]
    monkeypatch.setattr(permission_server.whatsapp_io, "list_self_messages",
                        lambda after, **kw: seq)
    monkeypatch.setattr(permission_server.config, "control_confirm_timeout", lambda: 300)
    out = permission_server.confirm_impl("Bash", {"command": "rm x"})
    assert json.loads(out)["behavior"] == "deny"

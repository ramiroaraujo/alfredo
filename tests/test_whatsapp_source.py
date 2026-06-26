import json

from tests.conftest import load_fixture
from alfredo.sources import whatsapp


def make_runner(captured):
    def run(args):
        captured.append(args)
        return load_fixture("wacli_messages.json")
    return run


def test_collect_whatsapp_parses_and_filters():
    captured = []
    cands = whatsapp.collect_whatsapp(
        "120363000000000001@g.us", "Grupo Core Uno",
        after="2026-06-18T00:00:00Z", run=make_runner(captured),
    )
    # Filters out FromMe and empty text → only MSG_A remains.
    assert [c.source_ref for c in cands] == ["MSG_A"]
    c = cands[0]
    assert c.channel_kind == "whatsapp"
    assert c.channel_ext_id == "120363000000000001@g.us"
    assert c.sender == "Vecino Uno"
    assert "kiosko" in c.text


def test_collect_whatsapp_passes_after_flag():
    captured = []
    whatsapp.collect_whatsapp(
        "x@g.us", "X", after="2026-06-18T00:00:00Z", run=make_runner(captured),
    )
    args = captured[0]
    assert "--after" in args
    assert args[args.index("--after") + 1] == "2026-06-18T00:00:00Z"
    assert "--chat" in args and "x@g.us" in args


def test_collect_whatsapp_no_after_omits_flag():
    captured = []
    whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=make_runner(captured))
    assert "--after" not in captured[0]


def test_collect_whatsapp_handles_null_messages():
    # wacli returns null messages for a channel with no messages in the window.
    def run(args):
        return '{"success": true, "data": {"messages": null}}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []


def test_collect_whatsapp_handles_null_data():
    def run(args):
        return '{"success": true, "data": null}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []


def test_fetch_message_ts_returns_timestamp():
    from alfredo.sources import whatsapp
    def run(args, **kw):
        assert "messages" in args and "show" in args and "--id" in args
        return json.dumps({"success": True, "data": {"Timestamp": "2026-06-01T01:03:41Z"}})
    assert whatsapp.fetch_message_ts("x@g.us", "MID1", run=run) == "2026-06-01T01:03:41Z"


def test_fetch_message_ts_none_on_failure():
    from alfredo.sources import whatsapp
    def run(args, **kw):
        return json.dumps({"success": False, "data": None, "error": "not found"})
    assert whatsapp.fetch_message_ts("x@g.us", "MID1", run=run) is None


def test_collect_dm_includes_from_me_context():
    from alfredo.sources import whatsapp
    msgs = {"data": {"messages": [
        {"MsgID": "A", "FromMe": False, "SenderName": "Contacto Uno",
         "Timestamp": "2026-06-20T10:00:00Z", "Text": "el arancel de pilates de Chico Uno?"},
        {"MsgID": "B", "FromMe": True,
         "Timestamp": "2026-06-20T10:05:00Z", "Text": "hoy te paso, 63?"},
        {"MsgID": "C", "FromMe": False, "Revoked": True,
         "Timestamp": "2026-06-20T10:06:00Z", "Text": "borrado"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("111@s.whatsapp.net", "Contacto Uno", after=None, run=run)
    by = {c.source_ref: c for c in cands}
    assert set(by) == {"A", "B"}            # Revoked C excluded; FromMe B included (it's a DM)
    assert by["B"].sender == "Ramiro (vos)"
    assert by["A"].sender == "Contacto Uno"


def test_collect_whatsapp_uses_filename_and_caption_for_media():
    # Attachments: wacli sets DisplayText='Sent document' and hides the data in
    # Filename/MediaCaption. The birthday date lives in the PDF filename.
    msgs = {"data": {"messages": [
        {"MsgID": "DOC", "FromMe": False, "SenderName": "Melody",
         "Timestamp": "2026-06-23T01:17:37Z",
         "DisplayText": "Sent document", "Text": "¡Recordatorio! ✨",
         "MediaType": "document", "MediaCaption": "¡Recordatorio! ✨",
         "Filename": "invitacion-SAM-26-06-26.pdf"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("g@g.us", "5to A", after=None, run=run)
    assert len(cands) == 1
    text = cands[0].text
    assert "invitacion-SAM-26-06-26.pdf" in text
    assert "Recordatorio" in text
    assert "Sent document" not in text
    assert cands[0].media_type == "document"   # marked to be enriched with vision


def test_collect_whatsapp_keeps_caption_less_image_for_enrichment():
    # Image with no caption nor filename: it is NO longer skipped. It is emitted with
    # media_type so the enrichment step downloads it and reads it with vision.
    msgs = {"data": {"messages": [
        {"MsgID": "IMG", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-23T01:17:37Z",
         "DisplayText": "Sent image", "MediaType": "image"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run)
    assert len(cands) == 1
    assert cands[0].media_type == "image"
    assert cands[0].source_ref == "IMG"
    assert "Sent image" not in cands[0].text


def test_collect_whatsapp_skips_non_visual_media():
    # video/sticker have no enrichment path → they are skipped in the collector.
    # audio is now accepted and emitted as a candidate for transcription.
    msgs = {"data": {"messages": [
        {"MsgID": "AUD", "FromMe": False, "SenderName": "Anita",
         "Timestamp": "2026-06-23T01:17:37Z",
         "DisplayText": "Sent audio", "Text": "[Audio]",
         "MediaType": "audio", "MediaCaption": "[Audio]"},
        {"MsgID": "STK", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-23T01:18:00Z", "MediaType": "sticker"},
        {"MsgID": "VID", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-23T01:19:00Z", "MediaType": "video"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run)
    assert len(cands) == 1
    assert cands[0].source_ref == "AUD"
    assert cands[0].media_type == "audio"


def test_collect_whatsapp_skips_empty_text_placeholder():
    # wacli renders '(message)' when a non-media message has no useful text
    # (reactions, empty replies, unsupported types). It must not enter as an item.
    msgs = {"data": {"messages": [
        {"MsgID": "M1", "FromMe": False, "SenderName": "Gisele",
         "Timestamp": "2026-06-20T10:00:00Z", "DisplayText": "(message)"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    assert whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run) == []


def test_collect_whatsapp_text_message_has_no_media_type():
    msgs = {"data": {"messages": [
        {"MsgID": "T", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-23T01:17:37Z", "Text": "hola, reunión el jueves"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run)
    assert cands[0].media_type is None


def test_collect_whatsapp_paginates_until_short_page():
    # wacli cuts off at `limit`. The collector must paginate by advancing --after until a
    # short page, deduplicating the boundary message (--after is inclusive).
    pages = [
        [{"MsgID": "A", "Timestamp": "2026-06-01T00:00:00Z", "Text": "a", "SenderName": "x"},
         {"MsgID": "B", "Timestamp": "2026-06-02T00:00:00Z", "Text": "b", "SenderName": "x"}],
        [{"MsgID": "B", "Timestamp": "2026-06-02T00:00:00Z", "Text": "b", "SenderName": "x"},
         {"MsgID": "C", "Timestamp": "2026-06-03T00:00:00Z", "Text": "c", "SenderName": "x"}],
        [{"MsgID": "C", "Timestamp": "2026-06-03T00:00:00Z", "Text": "c", "SenderName": "x"}],
    ]
    calls = []

    def run(args, **kw):
        idx = len(calls)
        calls.append(args)
        page = pages[idx] if idx < len(pages) else []
        return json.dumps({"data": {"messages": page}})

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after="2026-05-01T00:00:00Z",
                                      run=run, limit=2)
    assert [c.source_ref for c in cands] == ["A", "B", "C"]   # without duplicating B/C
    assert len(calls) == 3
    # the 2nd page advances the --after cursor to the last ts of the 1st
    assert calls[1][calls[1].index("--after") + 1] == "2026-06-02T00:00:00Z"


def test_collect_whatsapp_stops_when_page_has_no_new_messages():
    # wacli always returns the same full page (no real progress) → no infinite loop.
    page = [{"MsgID": "A", "Timestamp": "2026-06-01T00:00:00Z", "Text": "a", "SenderName": "x"},
            {"MsgID": "B", "Timestamp": "2026-06-01T00:00:00Z", "Text": "b", "SenderName": "x"}]
    calls = []

    def run(args, **kw):
        calls.append(args)
        return json.dumps({"data": {"messages": page}})

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run, limit=2)
    assert [c.source_ref for c in cands] == ["A", "B"]
    assert len(calls) == 2   # 2nd call brings nothing new → stops


def test_collect_whatsapp_retries_on_store_lock(monkeypatch):
    from alfredo.shell import ShellError
    monkeypatch.setattr("alfredo.shell.time.sleep", lambda _s: None)
    state = {"n": 0}
    page = {"data": {"messages": [
        {"MsgID": "A", "Timestamp": "2026-06-01T00:00:00Z", "Text": "a", "SenderName": "x"}]}}

    def run(args, **kw):
        state["n"] += 1
        if state["n"] == 1:
            raise ShellError(args, 1, "store is locked (another wacli is running?)")
        return json.dumps(page)

    cands = whatsapp.collect_whatsapp("g@g.us", "X", after=None, run=run)
    assert [c.source_ref for c in cands] == ["A"]
    assert state["n"] == 2   # retried after the lock


def test_collect_group_skips_from_me():
    from alfredo.sources import whatsapp
    msgs = {"data": {"messages": [
        {"MsgID": "A", "FromMe": False, "SenderName": "X",
         "Timestamp": "2026-06-20T10:00:00Z", "Text": "hola"},
        {"MsgID": "B", "FromMe": True,
         "Timestamp": "2026-06-20T10:05:00Z", "Text": "mi mensaje"},
    ]}}

    def run(args, **kw):
        return json.dumps(msgs)

    cands = whatsapp.collect_whatsapp("333@g.us", "Grupo", after=None, run=run)
    assert {c.source_ref for c in cands} == {"A"}   # FromMe B excluded in a group


def test_candidate_from_audio_message():
    msg = {
        "MsgID": "AUD1", "MediaType": "audio", "Timestamp": "2026-06-25T10:00:00Z",
        "SenderName": "Vecina", "MediaCaption": "[audio]", "Filename": "",
    }
    c = whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False)
    assert c is not None
    assert c.media_type == "audio"
    assert c.source_ref == "AUD1"
    assert c.text == ""          # no caption/filename → transcript fills it later


def test_candidate_from_video_still_dropped():
    msg = {"MsgID": "VID1", "MediaType": "video", "Timestamp": "2026-06-25T10:00:00Z",
           "SenderName": "X"}
    assert whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False) is None


def test_candidate_from_sticker_still_dropped():
    msg = {"MsgID": "ST1", "MediaType": "sticker", "Timestamp": "2026-06-25T10:00:00Z",
           "SenderName": "X"}
    assert whatsapp._candidate_from_msg(msg, "g@g.us", "Grupo", is_dm=False) is None

import json

from alfredo.sources import media
from alfredo.sources.base import Candidate


def _media_cand(ref="IMG", media_type="image", text=""):
    return Candidate.from_text(
        channel_kind="whatsapp", channel_ext_id="g@g.us", channel_name="5to A",
        source_ref=ref, sender="X", ts="2026-06-23T01:17:37Z",
        text=text, media_type=media_type,
    )


# ---------- describe_media ----------

def test_describe_media_downloads_then_reads_with_claude():
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        if "media" in args and "download" in args:
            return json.dumps({"success": True, "data": {"path": "/store/inv.pdf"}})
        # claude -p
        return json.dumps({"is_error": False, "result": "Cumple de Sam, vie 26/6 13:30, Altitude."})

    desc = media.describe_media("g@g.us", "DOC", run=run)
    assert desc == "Cumple de Sam, vie 26/6 13:30, Altitude."

    dl_args = calls[0][0]
    assert "--chat" in dl_args and "g@g.us" in dl_args
    assert "--id" in dl_args and "DOC" in dl_args

    cl_args, cl_kw = calls[1]
    assert "-p" in cl_args
    assert any("/store/inv.pdf" in a for a in cl_args)      # the path goes in the prompt
    assert "Read" in cl_args                                 # --allowedTools Read
    assert cl_kw.get("strip_anthropic_key") is True          # uses subscription, not API key


def test_describe_media_returns_none_when_download_fails():
    calls = []

    def run(args, **kw):
        calls.append(args)
        return json.dumps({"success": False, "data": None, "error": "not found"})

    assert media.describe_media("g@g.us", "DOC", run=run) is None
    assert len(calls) == 1   # does not call claude if the download failed


def test_describe_media_returns_none_when_download_raises():
    # Old expired media (HTTP 410): wacli exits with an error → must not abort, it is skipped.
    from alfredo.shell import ShellError

    def run(args, **kw):
        if "download" in args:
            raise ShellError(args, 1, '{"success":false,"error":"download failed with status code 410"}')
        raise AssertionError("must not call claude if the download failed")

    assert media.describe_media("g@g.us", "DOC", run=run) is None


def test_describe_media_returns_none_on_claude_error():
    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/x.pdf"}})
        return json.dumps({"is_error": True, "result": "Credit balance is too low"})

    assert media.describe_media("g@g.us", "DOC", run=run) is None


def test_describe_media_returns_none_when_nothing_useful():
    # Vision responds 'NADA' for social photos → discarded.
    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/x.jpg"}})
        return json.dumps({"is_error": False, "result": "NADA"})

    assert media.describe_media("g@g.us", "IMG", run=run) is None


# ---------- enrich ----------

def test_enrich_replaces_media_text_with_description():
    cand = _media_cand(ref="DOC", media_type="document", text="[adjunto: inv.pdf]")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/inv.pdf"}})
        return json.dumps({"is_error": False, "result": "Cumple Sam 26/6 13:30 Altitude."})

    out = media.enrich([cand], run=run)
    assert len(out) == 1
    assert "Altitude" in out[0].text
    assert "[adjunto: inv.pdf]" in out[0].text   # keeps the marker for traceability
    assert out[0].excerpt == out[0].text[:280]


def test_enrich_drops_media_that_yields_nothing():
    cand = _media_cand(ref="IMG", media_type="image", text="")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/x.jpg"}})
        return json.dumps({"is_error": False, "result": "NADA"})

    assert media.enrich([cand], run=run) == []


def test_enrich_passes_text_candidates_through_untouched():
    txt = Candidate.from_text(
        channel_kind="whatsapp", channel_ext_id="g@g.us", channel_name="X",
        source_ref="T", sender="X", ts="2026-06-23T01:17:37Z",
        text="reunión el jueves", media_type=None,
    )

    def run(args, **kw):
        raise AssertionError("must not touch text candidates")

    out = media.enrich([txt], run=run)
    assert out == [txt]


def test_enrich_preserves_order_of_mixed_candidates():
    txt = Candidate.from_text(
        channel_kind="whatsapp", channel_ext_id="g@g.us", channel_name="X",
        source_ref="T", sender="X", ts="2026-06-23T01:17:37Z", text="hola", media_type=None,
    )
    doc = _media_cand(ref="DOC", media_type="document", text="[adjunto: inv.pdf]")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/inv.pdf"}})
        return json.dumps({"is_error": False, "result": "evento el 26/6"})

    out = media.enrich([txt, doc], run=run)
    assert [c.source_ref for c in out] == ["T", "DOC"]
    assert "26/6" in out[1].text


# ---------- transcribe_audio ----------

def test_transcribe_audio_downloads_then_transcribes():
    calls = []

    def run(args, **kw):
        calls.append(args)
        if "media" in args and "download" in args:
            return json.dumps({"success": True, "data": {"path": "/store/voice.ogg"}})
        raise AssertionError("transcribe_audio must not call claude")

    seen = []
    out = media.transcribe_audio("g@g.us", "AUD1", run=run,
                                 transcribe_fn=lambda p: seen.append(p) or "traé la mochila")
    assert out == "traé la mochila"
    assert seen == ["/store/voice.ogg"]          # the downloaded path was transcribed
    dl_args = calls[0]
    assert "--chat" in dl_args and "g@g.us" in dl_args
    assert "--id" in dl_args and "AUD1" in dl_args


def test_transcribe_audio_none_when_download_fails():
    def run(args, **kw):
        return json.dumps({"success": False, "data": None})
    assert media.transcribe_audio("g@g.us", "AUD1", run=run,
                                  transcribe_fn=lambda p: "x") is None


def test_transcribe_audio_none_when_download_raises():
    from alfredo.shell import ShellError

    def run(args, **kw):
        raise ShellError(args, 1, '{"error":"download failed with status code 410"}')
    assert media.transcribe_audio("g@g.us", "AUD1", run=run,
                                  transcribe_fn=lambda p: "x") is None


# ---------- enrich routing ----------

def test_enrich_transcribes_audio_candidate():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/v.ogg"}})
        raise AssertionError("audio must not go through vision/claude")

    out = media.enrich([aud], run=run, transcribe_fn=lambda p: "buscar a las 15hs")
    assert len(out) == 1
    assert out[0].text == "buscar a las 15hs"
    assert out[0].excerpt == out[0].text[:280]


def test_enrich_drops_audio_with_no_transcript():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")

    def run(args, **kw):
        return json.dumps({"success": True, "data": {"path": "/v.ogg"}})

    assert media.enrich([aud], run=run, transcribe_fn=lambda p: None) == []


def test_enrich_routes_audio_and_image_independently():
    aud = _media_cand(ref="AUD1", media_type="audio", text="")
    img = _media_cand(ref="IMG1", media_type="image", text="")

    def run(args, **kw):
        if "download" in args:
            return json.dumps({"success": True, "data": {"path": "/f"}})
        # claude vision call (image only)
        return json.dumps({"is_error": False, "result": "flyer del evento 30/6"})

    out = media.enrich([aud, img], run=run, transcribe_fn=lambda p: "nota de voz")
    assert [c.source_ref for c in out] == ["AUD1", "IMG1"]   # order preserved
    assert out[0].text == "nota de voz"
    assert "30/6" in out[1].text

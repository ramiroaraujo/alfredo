from alfredo.sources import transcribe


def test_transcribe_returns_stripped_text():
    out = transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "  hola, traé la mochila  ")
    assert out == "hola, traé la mochila"


def test_transcribe_passes_the_path_to_the_backend():
    seen = []
    transcribe.transcribe("/store/voice.ogg", backend=lambda p: seen.append(p) or "ok ya")
    assert seen == ["/store/voice.ogg"]


def test_transcribe_none_when_too_short():
    # Whisper hallucinates tiny strings on silence/music → discard.
    assert transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "ya") is None


def test_transcribe_none_when_empty():
    assert transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "   ") is None


def test_transcribe_none_when_backend_raises():
    def boom(_p):
        raise RuntimeError("model load failed")
    assert transcribe.transcribe("/tmp/x.ogg", backend=boom) is None


def test_transcribe_keeps_exact_min_length():
    # _MIN_CHARS == 4: a 4-char transcript is kept (gate is >=, not >).
    assert transcribe.transcribe("/tmp/x.ogg", backend=lambda p: "hola") == "hola"

from alfredo.sources.base import Candidate


def test_candidate_excerpt_is_truncated():
    long = "x" * 500
    c = Candidate.from_text(
        channel_kind="whatsapp",
        channel_ext_id="a@g.us",
        channel_name="A",
        source_ref="M1",
        sender="Juan",
        ts="2026-06-01T00:00:00Z",
        text=long,
    )
    assert c.text == long
    assert len(c.excerpt) == 280


def test_candidate_short_text_excerpt_equals_text():
    c = Candidate.from_text(
        channel_kind="email",
        channel_ext_id="colegio.example",
        channel_name="Colegio Example",
        source_ref="g1",
        sender="sec@colegio.example",
        ts="2026-06-01",
        text="corto",
    )
    assert c.excerpt == "corto"

from alfredo.control import state


def test_cursor_roundtrip(tmp_db):
    assert state.read_cursor() == (None, None)
    state.write_cursor("2026-07-14T10:00:00Z", "MSG1")
    assert state.read_cursor() == ("2026-07-14T10:00:00Z", "MSG1")


def test_session_roundtrip_and_reset(tmp_db):
    assert state.read_session() is None
    state.write_session("sess-abc", now="2026-07-14T10:00:00Z")
    assert state.read_session() == "sess-abc"
    state.reset_session()
    assert state.read_session() is None


def test_reset_is_idempotent(tmp_db):
    state.reset_session()   # no file yet → no error
    assert state.read_session() is None

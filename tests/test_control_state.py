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


def test_read_cursor_tolerates_corrupt_file(tmp_db):
    from alfredo import config
    (config.ALFREDO_HOME / "control-state.json").write_text("{ not json")
    assert state.read_cursor() == (None, None)


def test_read_session_tolerates_corrupt_file(tmp_db):
    from alfredo import config
    (config.ALFREDO_HOME / "control-session.json").write_text("{{{")
    assert state.read_session() is None


def test_write_session_preserves_created_at(tmp_db):
    import json
    from alfredo import config
    state.write_session("S1", now="2026-07-14T09:00:00Z")
    state.write_session("S1", now="2026-07-14T10:00:00Z")
    d = json.loads((config.ALFREDO_HOME / "control-session.json").read_text())
    assert d["created_at"] == "2026-07-14T09:00:00Z"
    assert d["last_used_at"] == "2026-07-14T10:00:00Z"

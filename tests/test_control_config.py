from alfredo import config


def test_control_defaults_when_no_local(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.control_prefix() == "."
    assert config.control_model() == config.CONTROL_MODEL
    assert config.control_poll_interval() == config.CONTROL_POLL_INTERVAL
    assert config.control_enabled() is False          # opt-in: off unless enabled=true
    assert "Read" in config.control_allowed_tools()


def test_control_overrides_from_local(monkeypatch):
    monkeypatch.setattr(config, "load_local", lambda: {"control": {
        "enabled": True, "prefix": "@", "poll_interval_secs": 5,
        "model": "claude-sonnet-5", "allowed_tools": ["Read", "Grep"],
        "confirm_timeout_secs": 60, "reply_char_cap": 100, "ack": False,
        "working_dir": "/tmp/repo",
    }})
    assert config.control_enabled() is True
    assert config.control_prefix() == "@"
    assert config.control_poll_interval() == 5
    assert config.control_model() == "claude-sonnet-5"
    assert config.control_allowed_tools() == ["Read", "Grep"]
    assert config.control_confirm_timeout() == 60
    assert config.control_reply_cap() == 100
    assert config.control_ack() is False
    assert config.control_working_dir() == "/tmp/repo"

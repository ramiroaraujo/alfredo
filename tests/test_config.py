from alfredo import config


def test_accessors_empty_when_no_local_file(tmp_db):
    # tmp_db points ALFREDO_HOME at a tmp dir without alfredo.local.toml.
    assert config.own_jid() == ""
    assert config.family_map() == ""
    assert config.seed_channel_defs() == []


def test_accessors_read_local_toml(local_config):
    assert config.own_jid() == "5490000000000@s.whatsapp.net"
    assert "Hijo Uno" in config.family_map()
    defs = config.seed_channel_defs()
    assert any(d["ext_id"] == "120363000000000001@g.us" and d["tier"] == "core"
               for d in defs)


def test_local_config_env_override(tmp_path, monkeypatch):
    p = tmp_path / "custom.toml"
    p.write_text('own_jid = "x@s.whatsapp.net"\n')
    monkeypatch.setenv("ALFREDO_LOCAL_CONFIG", str(p))
    assert config.own_jid() == "x@s.whatsapp.net"


def test_gmail_account_index_default(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.gmail_account_index() == "0"


def test_gmail_account_index_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {"gmail_account_index": 2})
    assert config.gmail_account_index() == "2"


def test_private_contacts_default(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.private_contacts() == []


def test_private_contacts_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {"private_contacts": ["Contacto Uno", "Contacto Dos"]})
    assert config.private_contacts() == ["Contacto Uno", "Contacto Dos"]


def test_people_map_default_and_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.people_map() == ""
    monkeypatch.setattr(config, "load_local", lambda: {"people_map": "Contacto Uno = mamá de Chica Uno"})
    assert config.people_map() == "Contacto Uno = mamá de Chica Uno"


def test_work_classifier_model_default():
    from alfredo import config
    assert config.WORK_CLASSIFIER_MODEL == "claude-opus-4-8"


def test_work_window_constants():
    from alfredo import config
    assert config.WORK_SEED_DAYS == 7
    assert config.WORK_FOLLOWUP_DAYS == 14


def test_work_model_env_override(monkeypatch):
    # ALFREDO_WORK_MODEL overrides the default at import time.
    import importlib
    from alfredo import config
    monkeypatch.setenv("ALFREDO_WORK_MODEL", "claude-sonnet-4-6")
    importlib.reload(config)
    try:
        assert config.WORK_CLASSIFIER_MODEL == "claude-sonnet-4-6"
    finally:
        monkeypatch.delenv("ALFREDO_WORK_MODEL", raising=False)
        importlib.reload(config)  # restore defaults for the rest of the suite


def test_whisper_defaults():
    from alfredo import config
    assert config.WHISPER_MODEL == "mlx-community/whisper-large-v3-turbo"
    assert config.TRANSCRIBE_LANG == "es"


def test_whisper_env_override(monkeypatch):
    import importlib
    from alfredo import config
    monkeypatch.setenv("ALFREDO_WHISPER_MODEL", "mlx-community/whisper-tiny")
    monkeypatch.setenv("ALFREDO_TRANSCRIBE_LANG", "en")
    importlib.reload(config)
    try:
        assert config.WHISPER_MODEL == "mlx-community/whisper-tiny"
        assert config.TRANSCRIBE_LANG == "en"
    finally:
        monkeypatch.delenv("ALFREDO_WHISPER_MODEL", raising=False)
        monkeypatch.delenv("ALFREDO_TRANSCRIBE_LANG", raising=False)
        importlib.reload(config)

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

# Config local de prueba: datos 100% SINTÉTICOS (sin PII real — ni teléfonos,
# ni nombres de hijos, ni JIDs reales). Los JIDs sintéticos se reusan en los
# demás fixtures (wacli_chats.json, wacli_messages.json) para que matcheen.
LOCAL_CONFIG_TOML = '''\
own_jid = "5490000000000@s.whatsapp.net"
family_map = "- Hijo Uno -> Grado A.\\n- Hija Dos -> Grado B."

[[channels]]
kind = "whatsapp"
ext_id = "120363000000000001@g.us"
name = "Grupo Core Uno"
tier = "core"

[[channels]]
kind = "whatsapp"
ext_id = "120363000000000002@g.us"
name = "Grupo Core Dos"
tier = "core"

[[channels]]
kind = "whatsapp"
ext_id = "120363000000000003@g.us"
name = "Grupo Candidato"
tier = "candidate"

[[channels]]
kind = "email"
ext_id = "colegio.example"
name = "Colegio Example"
tier = "core"
'''


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """DB sqlite temporal; redirige config.ALFREDO_HOME y config.DB_PATH."""
    from alfredo import config

    db_path = tmp_path / "alfredo.db"
    monkeypatch.setattr(config, "ALFREDO_HOME", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    return db_path


@pytest.fixture
def local_config(tmp_db, tmp_path):
    """Escribe alfredo.local.toml en ALFREDO_HOME (=tmp_path) para PII en tests."""
    (tmp_path / "alfredo.local.toml").write_text(LOCAL_CONFIG_TOML)
    return tmp_path / "alfredo.local.toml"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


WORK_CONFIG_TOML = '''\
work_email = "ramiro@example.com"
slack_user_id = "U_TEST"
slack_workspace = "exampleworkspace"
'''


@pytest.fixture
def work_db(tmp_path, monkeypatch):
    """Temp work DB + synthetic alfredo-work.local.toml; redirects config paths."""
    from alfredo import config

    monkeypatch.setattr(config, "ALFREDO_HOME", tmp_path)
    monkeypatch.setattr(config, "WORK_DB_PATH", tmp_path / "alfredo-work.db")
    monkeypatch.setenv("ALFREDO_WORK_CONFIG", str(tmp_path / "alfredo-work.local.toml"))
    (tmp_path / "alfredo-work.local.toml").write_text(WORK_CONFIG_TOML)
    return tmp_path / "alfredo-work.db"

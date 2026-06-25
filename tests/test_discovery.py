import json

from tests.conftest import load_fixture
from alfredo import config, db, discovery
from alfredo.seeds import seed_channels


def test_seed_channels_inserts_from_local_config(local_config):
    conn = db.connect()
    db.init_db(conn)
    nuevos = seed_channels(conn)
    assert nuevos == len(config.seed_channel_defs())
    core = db.channels_by_tier(conn, ["core"])
    assert any(c["ext_id"] == "120363000000000001@g.us" for c in core)


def test_discover_marks_unknown_groups_as_candidate(local_config):
    conn = db.connect()
    db.init_db(conn)
    seed_channels(conn)  # Grupo Core Uno ya es core (del config local de prueba)

    def run(args):
        return load_fixture("wacli_chats.json")

    nuevos = discovery.discover_whatsapp_channels(conn, run=run)
    # Solo el grupo desconocido; ignora el user y el ya-conocido.
    assert nuevos == ["120363000000000099@g.us"]
    row = db.get_channel_by_ext(conn, "120363000000000099@g.us")
    assert row["tier"] == "candidate"
    # No degrada el tier del conocido.
    assert db.get_channel_by_ext(conn, "120363000000000001@g.us")["tier"] == "core"


def test_discover_handles_null_data(tmp_db):
    conn = db.connect()
    db.init_db(conn)

    def run(args):
        return '{"success": true, "data": null}'

    assert discovery.discover_whatsapp_channels(conn, run=run) == []


def test_discover_whitelisted_dm_as_watch(tmp_db, monkeypatch):
    from alfredo import config, db, discovery
    monkeypatch.setattr(config, "private_contacts", lambda: ["contacto uno"])
    conn = db.connect()
    db.init_db(conn)
    chats = {"data": [
        {"jid": "111@s.whatsapp.net", "kind": "dm", "name": "Contacto Uno Pilates"},
        {"jid": "222@s.whatsapp.net", "kind": "dm", "name": "Plomero"},
        {"jid": "333@g.us", "kind": "group", "name": "Grupo Y"},
        {"jid": "444@broadcast", "kind": "broadcast", "name": "Bcast"},
    ]}

    def run(args, **kw):
        return json.dumps(chats)

    discovery.discover_whatsapp_channels(conn, run=run)
    rows = {r["ext_id"]: r["tier"]
            for r in conn.execute("SELECT ext_id, tier FROM channels").fetchall()}
    assert rows.get("111@s.whatsapp.net") == "watch"   # DM whitelisted → recolectado
    assert "222@s.whatsapp.net" not in rows            # DM no-whitelisted → no registrado
    assert rows.get("333@g.us") == "candidate"         # grupo (sin cambios)
    assert "444@broadcast" not in rows                 # broadcast ignorado

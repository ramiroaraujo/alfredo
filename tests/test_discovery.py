import json

from tests.conftest import load_fixture
from alfredo import config, db, discovery
from alfredo.seeds import seed_channels


def test_seed_channels_inserts_from_local_config(local_config):
    conn = db.connect()
    db.init_db(conn)
    new = seed_channels(conn)
    assert new == len(config.seed_channel_defs())
    core = db.channels_by_tier(conn, ["core"])
    assert any(c["ext_id"] == "120363000000000001@g.us" for c in core)


def test_discover_marks_unknown_groups_as_candidate(local_config):
    conn = db.connect()
    db.init_db(conn)
    seed_channels(conn)  # Grupo Core Uno is already core (from the local test config)

    def run(args):
        return load_fixture("wacli_chats.json")

    new = discovery.discover_whatsapp_channels(conn, run=run)
    # Only the unknown group; ignores the user and the already-known one.
    assert new == ["120363000000000099@g.us"]
    row = db.get_channel_by_ext(conn, "120363000000000099@g.us")
    assert row["tier"] == "candidate"
    # Does not downgrade the known channel's tier.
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
    assert rows.get("111@s.whatsapp.net") == "watch"   # whitelisted DM → collected
    assert "222@s.whatsapp.net" not in rows            # non-whitelisted DM → not registered
    assert rows.get("333@g.us") == "candidate"         # group (unchanged)
    assert "444@broadcast" not in rows                 # broadcast ignored

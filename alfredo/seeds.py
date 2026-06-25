"""Initial channel seed. The definitions (with private JIDs) live in
~/.alfredo/alfredo.local.toml → config.seed_channel_defs(), NOT in this file."""
from __future__ import annotations

from alfredo import config, db


def seed_channels(conn) -> int:
    """Upsert the channels defined in the local config. Returns the number newly inserted."""
    new_count = 0
    for ch in config.seed_channel_defs():
        before = db.get_channel_by_ext(conn, ch["ext_id"])
        db.upsert_channel(conn, kind=ch["kind"], ext_id=ch["ext_id"],
                          name=ch["name"], tier=ch["tier"])
        if before is None:
            new_count += 1
    return new_count

"""Capa de acceso a SQLite (source of truth)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from alfredo import config

_SCHEMA = Path(__file__).parent / "schema.sql"

_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
    ("source_ts", "TEXT"),
    ("is_event", "INTEGER NOT NULL DEFAULT 0"),
    ("calendar_event_id", "TEXT"),
    ("calendar_synced_at", "TEXT"),
)


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate(conn: sqlite3.Connection, columns) -> None:
    """Agrega columnas nuevas a items si faltan (idempotente, para DBs viejas).
    No commitea: init_db es dueño del commit."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    for name, decl in columns:
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")


def init_db(conn: sqlite3.Connection, extra_item_columns: tuple = ()) -> None:
    conn.executescript(_SCHEMA.read_text())
    _migrate(conn, _ITEM_COLUMNS + tuple(extra_item_columns))
    conn.commit()


def upsert_channel(conn, *, kind: str, ext_id: str, name: str, tier: str) -> int:
    existing = get_channel_by_ext(conn, ext_id)
    if existing is None:
        cur = conn.execute(
            "INSERT INTO channels (kind, ext_id, name, tier) VALUES (?,?,?,?)",
            (kind, ext_id, name, tier),
        )
        conn.commit()
        return int(cur.lastrowid)
    # Actualiza nombre/updated_at pero NO pisa el tier ya decidido.
    conn.execute(
        "UPDATE channels SET name=?, updated_at=datetime('now') WHERE id=?",
        (name, existing["id"]),
    )
    conn.commit()
    return int(existing["id"])


def get_channel_by_ext(conn, ext_id: str):
    return conn.execute("SELECT * FROM channels WHERE ext_id=?", (ext_id,)).fetchone()


def channels_by_tier(conn, tiers: list[str]):
    placeholders = ",".join("?" for _ in tiers)
    return conn.execute(
        f"SELECT * FROM channels WHERE tier IN ({placeholders}) ORDER BY id",
        tiers,
    ).fetchall()


def get_watermark(conn, channel_ext_id: str):
    return conn.execute(
        "SELECT * FROM watermarks WHERE channel_ext_id=?", (channel_ext_id,)
    ).fetchone()


def set_watermark(conn, channel_ext_id: str, last_ts: str, last_msg_id: str) -> None:
    conn.execute(
        """INSERT INTO watermarks (channel_ext_id, last_ts, last_msg_id, updated_at)
           VALUES (?,?,?,datetime('now'))
           ON CONFLICT(channel_ext_id) DO UPDATE SET
             last_ts=excluded.last_ts,
             last_msg_id=excluded.last_msg_id,
             updated_at=datetime('now')""",
        (channel_ext_id, last_ts, last_msg_id),
    )
    conn.commit()

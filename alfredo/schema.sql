CREATE TABLE IF NOT EXISTS channels (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,            -- 'whatsapp' | 'email'
  ext_id      TEXT NOT NULL UNIQUE,     -- jid de WhatsApp o dominio/email de Gmail
  name        TEXT,
  tier        TEXT NOT NULL DEFAULT 'candidate', -- 'core'|'watch'|'candidate'|'ignored'
  notes       TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS items (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  channel_id     INTEGER NOT NULL REFERENCES channels(id),
  kind           TEXT NOT NULL,         -- 'action' | 'notice'
  status         TEXT NOT NULL,         -- 'pending_review'|'open'|'done'|'dismissed'|'merged'
  title          TEXT NOT NULL,
  detail         TEXT,
  due_date       TEXT,
  due_time       TEXT,
  location       TEXT,
  amount         TEXT,
  who            TEXT,
  confidence     REAL,
  agent_question TEXT,
  source_ref     TEXT NOT NULL,         -- MsgID de wacli o id de Gmail
  source_excerpt TEXT,
  reminder_id    TEXT,
  reminder_synced_at TEXT,
  urgency        TEXT,
  source_ts      TEXT,
  created_at     TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
  done_at        TEXT,
  UNIQUE (channel_id, source_ref)
);

CREATE TABLE IF NOT EXISTS watermarks (
  channel_ext_id TEXT PRIMARY KEY,      -- jid o dominio/email
  last_ts        TEXT,                  -- RFC3339 (WhatsApp) o 'YYYY-MM-DD' (Gmail)
  last_msg_id    TEXT,
  updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS decisions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id    INTEGER REFERENCES items(id),
  channel_id INTEGER REFERENCES channels(id),
  kind       TEXT NOT NULL,             -- 'dismiss'|'promote_core'|'ignore_channel'|'confirm'|'done'
  pattern    TEXT,
  note       TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_due ON items(due_date);

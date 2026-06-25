# Alfredo — Fase 1 (MVP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the batch pipeline `collector → classifier → store → notifier` that, 2x/day after `wacli sync`, distills WhatsApp + personal Gmail into a task list of pending items in SQLite and sends 1 note to WhatsApp.

**Architecture:** Python package (`alfredo/`) runnable with `python -m alfredo`. Each external boundary (wacli, gws-personal, claude) is invoked by subprocess behind an injectable `runner`, so tests run with fixtures without touching the network or the CLIs. SQLite (stdlib `sqlite3`) is the source of truth: channels, items, watermarks, decisions. The classifier is a headless run of `claude -p` (Sonnet 4.6) that returns a JSON array of verdicts. The collector reads only what's new from watermarks; the store does idempotent upsert and dedup; the notifier sends a single note to the user's "personal note".

**Tech Stack:** Python 3.14 (stdlib only at runtime: `sqlite3`, `subprocess`, `json`, `datetime`, `argparse`, `dataclasses`), `pytest` (dev), external CLIs `wacli`, `gws-personal`, `claude`.

## Global Constraints

- All the code lives in `/Users/ramiroaraujo/Development/alfredo`. Do not write outside of there.
- Project language: Spanish (Argentina). Mixing ES/EN in code/comments is OK.
- Runtime with no third-party dependencies: only Python stdlib. `pytest` is dev-only.
- **The classifier MUST invoke `claude` with `ANTHROPIC_API_KEY` removed from the env** — otherwise the headless run falls back to the API account with no credit ("Credit balance is too low"). Verified in session.
- Classifier model: `claude-sonnet-4-6` (constant `CLASSIFIER_MODEL`).
- gws ALWAYS via the `gws-personal` wrapper (never `gws` directly). Its stdout carries a log line on stderr (`Using keyring backend: keyring`) → capture stdout only.
- **Privacy (project standard, HANDOFF.md:7 / README "Do not publish"):** no private family data (own JID, family map, group JIDs, children's names) goes into code tracked by git. All of that lives in a local file **outside the repo**: `~/.alfredo/alfredo.local.toml` (override with env `ALFREDO_LOCAL_CONFIG`), parsed with `tomllib` (stdlib). `config.py` loads it with `load_local()` and exposes `own_jid()`, `family_map()`, `seed_channel_defs()`. If the file doesn't exist, they return empty (does not fail on import — key for tests).
- Own JID (notification target, "message yourself"): `5490000000000@s.whatsapp.net` — lives in `alfredo.local.toml`, NOT in the repo.
- Existing LaunchAgent `com.ramiroaraujo.wacli-sync` runs `wacli sync --once --idle-exit 20s --max-reconnect 3m` at 13:00 and 21:00, `RunAtLoad=false`, log in `~/.wacli/sync-cron.log`.
- Golden rule of the classifier: **when in doubt, don't guess** → `uncertain` with `agent_question`, never confirms nor discards.
- The "done" of a pending item is a deliberate user action (no auto-closing).
- Alfredo's state (DB) lives in `~/.alfredo/alfredo.db` (override with env `ALFREDO_HOME`). Never commit the DB.

## File Structure

```
alfredo/
  pyproject.toml                 # metadata + pytest config; no runtime deps
  .gitignore                     # .venv, __pycache__, *.db, local data
  alfredo/
    __init__.py
    __main__.py                  # python -m alfredo → cli.main()
    config.py                    # paths, constants (OWN_JID, model, SEED_DAYS, family map)
    seeds.py                     # seed of core/candidate channels (WhatsApp JIDs + email domains)
    shell.py                     # run_cmd(): subprocess wrapper + ShellError; strip of ANTHROPIC_API_KEY
    db.py                        # sqlite connection, init_db(), upserts, queries
    schema.sql                   # DDL (channels, items, watermarks, decisions)
    sources/
      __init__.py
      base.py                    # dataclass Candidate; Runner type
      whatsapp.py                # collect_whatsapp(): wacli messages/chats → Candidate
      gmail.py                   # collect_gmail(): gws-personal gmail → Candidate
    discovery.py                 # discovers new channels → upsert tier='candidate'
    collector.py                 # orchestrates sources from watermarks → list[Candidate]
    classifier_prompt.md         # rubric + family map (the "brain")
    classifier.py                # build_prompt(), classify() via claude -p, parse verdicts
    store.py                     # apply_verdicts(): items upsert + dedup + watermark advance + decisions
    notifier.py                  # build_digest(), notify() → 1 wacli note
    cli.py                       # argparse: run | seed | channels | items | item
  scripts/
    alfredo-cron.sh              # wacli sync --once … && python -m alfredo run
  tests/
    conftest.py                  # fixtures: temporary db, fake runner
    fixtures/
      wacli_messages.json
      wacli_chats.json
      gmail_list.json
      gmail_read.json
      classifier_result.json
    test_db.py
    test_whatsapp_source.py
    test_gmail_source.py
    test_discovery.py
    test_collector.py
    test_classifier.py
    test_store.py
    test_notifier.py
    test_cli.py
```

Each file has a single responsibility: `shell` isolates subprocess; `sources/*` parse a single CLI into `Candidate`; `collector` decides *what* to read based on watermarks/tiers; `classifier` is text→verdicts; `store` is the only writer of items; `notifier` the only output to WhatsApp; `cli` wires everything together.

---

### Task 1: Scaffold the package, config and shell runner

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `alfredo/__init__.py`
- Create: `alfredo/config.py`
- Create: `alfredo/shell.py`
- Create: `tests/conftest.py`
- Test: `tests/test_shell.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: nothing (first task).
- Produces:
  - `alfredo.config`: `ALFREDO_HOME: Path`, `DB_PATH: Path`, `CLASSIFIER_MODEL: str = "claude-sonnet-4-6"`, `SEED_DAYS: int = 30`, `WACLI_BIN="wacli"`, `GWS_BIN="gws-personal"`, `CLAUDE_BIN="claude"`.
  - **Private data via local file** (NOT literals in the repo): `config.load_local() -> dict` (reads `~/.alfredo/alfredo.local.toml` with `tomllib`, `{}` if missing), and the accessors `config.own_jid() -> str`, `config.family_map() -> str`, `config.seed_channel_defs() -> list[dict]`. They resolve the path by reading `ALFREDO_HOME`/`ALFREDO_LOCAL_CONFIG` **on each call** (so the test monkeypatch works).
  - `alfredo.shell.ShellError(Exception)` with `.args_list`, `.returncode`, `.stderr`.
  - `alfredo.shell.run_cmd(args: list[str], *, strip_anthropic_key: bool = False, input_text: str | None = None, timeout: int = 300) -> str` — returns stdout; raises `ShellError` if returncode != 0.

- [ ] **Step 1: Create `pyproject.toml`**

```toml
[project]
name = "alfredo"
version = "0.1.0"
description = "Family butler: distills WhatsApp + Gmail into a task list"
requires-python = ">=3.12"

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools.packages.find]
include = ["alfredo*"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
```

- [ ] **Step 2: Create `.gitignore`**

```gitignore
.venv/
venv/
__pycache__/
*.pyc
*.db
*.db-journal
data/
.pytest_cache/
.env
.DS_Store
*.local.toml
.superpowers/
.serena/
```

- [ ] **Step 3: Create `alfredo/__init__.py`**

```python
"""Alfredo — family butler (Phase 1 MVP)."""

__version__ = "0.1.0"
```

- [ ] **Step 4: Create `alfredo/config.py`**

No PII in the repo: the own JID, the family map and the channel seeds live in `~/.alfredo/alfredo.local.toml` (outside the repo), loaded with `tomllib`. The accessors resolve the path on each call so the `ALFREDO_HOME` monkeypatch in tests works.

```python
"""Alfredo's constants and paths. The private family data does NOT live here:
it's in ~/.alfredo/alfredo.local.toml (outside the repo), loaded with load_local()."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

ALFREDO_HOME = Path(os.environ.get("ALFREDO_HOME", Path.home() / ".alfredo"))
DB_PATH = ALFREDO_HOME / "alfredo.db"

# External binaries (overridable by env, useful in tests/CI).
WACLI_BIN = os.environ.get("ALFREDO_WACLI_BIN", "wacli")
GWS_BIN = os.environ.get("ALFREDO_GWS_BIN", "gws-personal")
CLAUDE_BIN = os.environ.get("ALFREDO_CLAUDE_BIN", "claude")

# Classifier.
CLASSIFIER_MODEL = "claude-sonnet-4-6"

# Initial seed: sweep the last month.
SEED_DAYS = 30


def _local_config_path() -> Path:
    override = os.environ.get("ALFREDO_LOCAL_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo.local.toml"


def load_local() -> dict:
    """Loads the local config (PII). Returns {} if it doesn't exist."""
    path = _local_config_path()
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text())


def own_jid() -> str:
    """Own JID for the personal note ('message yourself')."""
    return load_local().get("own_jid", "")


def family_map() -> str:
    """Family map injected into the classifier (who each thing applies to)."""
    return load_local().get("family_map", "")


def seed_channel_defs() -> list[dict]:
    """Seed channel definitions (kind/ext_id/name/tier) from the local config."""
    return load_local().get("channels", [])
```

- [ ] **Step 5: Write the failing test — `tests/test_shell.py`**

```python
import pytest

from alfredo import shell


def test_run_cmd_returns_stdout():
    out = shell.run_cmd(["printf", "hi"])
    assert out == "hi"


def test_run_cmd_raises_on_failure():
    with pytest.raises(shell.ShellError) as exc:
        shell.run_cmd(["sh", "-c", "echo boom >&2; exit 3"])
    assert exc.value.returncode == 3
    assert "boom" in exc.value.stderr


def test_run_cmd_strips_anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    out = shell.run_cmd(
        ["sh", "-c", 'echo "key=[${ANTHROPIC_API_KEY:-unset}]"'],
        strip_anthropic_key=True,
    )
    assert out.strip() == "key=[unset]"
```

- [ ] **Step 6: Run the test and verify it fails**

Run: `python -m pytest tests/test_shell.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.shell'`

- [ ] **Step 7: Implement `alfredo/shell.py`**

```python
"""Subprocess wrapper: the single gateway to the external CLIs."""
from __future__ import annotations

import os
import subprocess


class ShellError(Exception):
    def __init__(self, args_list: list[str], returncode: int, stderr: str):
        self.args_list = args_list
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{args_list[0]} exited with {returncode}: {stderr.strip()[:300]}")


def run_cmd(
    args: list[str],
    *,
    strip_anthropic_key: bool = False,
    input_text: str | None = None,
    timeout: int = 300,
) -> str:
    """Runs `args`, returns stdout. Raises ShellError if returncode != 0."""
    env = os.environ.copy()
    if strip_anthropic_key:
        env.pop("ANTHROPIC_API_KEY", None)
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        env=env,
        input=input_text,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise ShellError(args, proc.returncode, proc.stderr)
    return proc.stdout
```

- [ ] **Step 8: Create `tests/conftest.py` (shared fixtures)**

```python
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

# Test local config: 100% SYNTHETIC data (no real PII — no phone numbers,
# no children's names, no real JIDs). The synthetic JIDs are reused in the
# other fixtures (wacli_chats.json, wacli_messages.json) so they match.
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
    """Temporary sqlite DB; redirects config.ALFREDO_HOME and config.DB_PATH."""
    from alfredo import config

    db_path = tmp_path / "alfredo.db"
    monkeypatch.setattr(config, "ALFREDO_HOME", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    return db_path


@pytest.fixture
def local_config(tmp_db, tmp_path):
    """Writes alfredo.local.toml in ALFREDO_HOME (=tmp_path) for PII in tests."""
    (tmp_path / "alfredo.local.toml").write_text(LOCAL_CONFIG_TOML)
    return tmp_path / "alfredo.local.toml"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text()
```

- [ ] **Step 9: Create `tests/test_config.py` (loading the local config)**

```python
from alfredo import config


def test_accessors_empty_when_no_local_file(tmp_db):
    # tmp_db points ALFREDO_HOME at a tmp without alfredo.local.toml.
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
```

- [ ] **Step 10: Run the tests and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_shell.py tests/test_config.py -v`
Expected: PASS (6 passed)

- [ ] **Step 11: Commit**

```bash
git add pyproject.toml .gitignore alfredo/__init__.py alfredo/config.py alfredo/shell.py tests/conftest.py tests/test_shell.py tests/test_config.py
git commit -m "feat: scaffold alfredo package + config (PII in local toml) + shell runner"
```

---

### Task 2: SQLite schema and db layer

**Files:**
- Create: `alfredo/schema.sql`
- Create: `alfredo/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `alfredo.config.DB_PATH`.
- Produces:
  - `alfredo.db.connect() -> sqlite3.Connection` (row_factory = Row; foreign_keys ON).
  - `alfredo.db.init_db(conn) -> None` (idempotent, runs `schema.sql`).
  - `alfredo.db.upsert_channel(conn, *, kind, ext_id, name, tier) -> int` (returns channel_id; does not overwrite an existing tier).
  - `alfredo.db.get_channel_by_ext(conn, ext_id) -> sqlite3.Row | None`.
  - `alfredo.db.channels_by_tier(conn, tiers: list[str]) -> list[sqlite3.Row]`.
  - `alfredo.db.get_watermark(conn, channel_ext_id) -> sqlite3.Row | None`.
  - `alfredo.db.set_watermark(conn, channel_ext_id, last_ts, last_msg_id) -> None`.

- [ ] **Step 1: Create `alfredo/schema.sql`**

```sql
CREATE TABLE IF NOT EXISTS channels (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,            -- 'whatsapp' | 'email'
  ext_id      TEXT NOT NULL UNIQUE,     -- WhatsApp jid or Gmail domain/email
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
  status         TEXT NOT NULL,         -- 'pending_review'|'open'|'done'|'dismissed'
  title          TEXT NOT NULL,
  detail         TEXT,
  due_date       TEXT,
  due_time       TEXT,
  location       TEXT,
  amount         TEXT,
  who            TEXT,
  confidence     REAL,
  agent_question TEXT,
  source_ref     TEXT NOT NULL,         -- wacli MsgID or Gmail id
  source_excerpt TEXT,
  created_at     TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
  done_at        TEXT,
  UNIQUE (channel_id, source_ref)
);

CREATE TABLE IF NOT EXISTS watermarks (
  channel_ext_id TEXT PRIMARY KEY,      -- jid or domain/email
  last_ts        TEXT,                  -- RFC3339 (WhatsApp) or 'YYYY-MM-DD' (Gmail)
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
```

- [ ] **Step 2: Write the failing test — `tests/test_db.py`**

```python
from alfredo import db


def test_init_db_creates_tables(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"channels", "items", "watermarks", "decisions"} <= names


def test_init_db_is_idempotent(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.init_db(conn)  # must not blow up
    assert conn.execute("SELECT count(*) FROM channels").fetchone()[0] == 0


def test_upsert_channel_inserts_then_returns_same_id(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    again = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X2", tier="watch")
    assert cid == again
    row = db.get_channel_by_ext(conn, "x@g.us")
    assert row["tier"] == "core"  # does not overwrite an existing tier
    assert row["name"] == "X2"    # does update the name


def test_watermark_roundtrip(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    assert db.get_watermark(conn, "x@g.us") is None
    db.set_watermark(conn, "x@g.us", "2026-06-01T00:00:00Z", "MSG1")
    db.set_watermark(conn, "x@g.us", "2026-06-02T00:00:00Z", "MSG2")
    wm = db.get_watermark(conn, "x@g.us")
    assert wm["last_ts"] == "2026-06-02T00:00:00Z"
    assert wm["last_msg_id"] == "MSG2"


def test_channels_by_tier(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="a@g.us", name="A", tier="core")
    db.upsert_channel(conn, kind="whatsapp", ext_id="b@g.us", name="B", tier="ignored")
    rows = db.channels_by_tier(conn, ["core", "watch"])
    assert [r["ext_id"] for r in rows] == ["a@g.us"]
```

- [ ] **Step 3: Run the test and verify it fails**

Run: `python -m pytest tests/test_db.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.db'`

- [ ] **Step 4: Implement `alfredo/db.py`**

```python
"""SQLite access layer (source of truth)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from alfredo import config

_SCHEMA = Path(__file__).parent / "schema.sql"


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA.read_text())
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
    # Updates name/updated_at but does NOT overwrite the already-decided tier.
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
```

- [ ] **Step 5: Run the tests and verify they pass**

Run: `python -m pytest tests/test_db.py -v`
Expected: PASS (5 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py tests/test_db.py
git commit -m "feat: SQLite schema + db layer (channels, items, watermarks, decisions)"
```

---

### Task 3: Candidate model and Runner type

**Files:**
- Create: `alfredo/sources/__init__.py`
- Create: `alfredo/sources/base.py`
- Test: `tests/test_candidate.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `alfredo.sources.base.Candidate` (dataclass) with fields: `channel_kind: str`, `channel_ext_id: str`, `channel_name: str`, `source_ref: str`, `sender: str`, `ts: str`, `text: str`, `excerpt: str`.
  - `alfredo.sources.base.Candidate.from_text(...)` helper that trims `excerpt` to 280 chars.
  - `alfredo.sources.base.Runner` = `Callable[[list[str]], str]` (type alias). Default = `alfredo.shell.run_cmd`.

- [ ] **Step 1: Create `alfredo/sources/__init__.py`** (empty)

```python
```

- [ ] **Step 2: Write the failing test — `tests/test_candidate.py`**

```python
from alfredo.sources.base import Candidate


def test_candidate_excerpt_is_truncated():
    long = "x" * 500
    c = Candidate.from_text(
        channel_kind="whatsapp",
        channel_ext_id="a@g.us",
        channel_name="A",
        source_ref="M1",
        sender="Juan",
        ts="2026-06-01T00:00:00Z",
        text=long,
    )
    assert c.text == long
    assert len(c.excerpt) == 280


def test_candidate_short_text_excerpt_equals_text():
    c = Candidate.from_text(
        channel_kind="email",
        channel_ext_id="colegio.example",
        channel_name="Colegio Example",
        source_ref="g1",
        sender="sec@colegio.example",
        ts="2026-06-01",
        text="short",
    )
    assert c.excerpt == "short"
```

- [ ] **Step 3: Run the test and verify it fails**

Run: `python -m pytest tests/test_candidate.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.sources.base'`

- [ ] **Step 4: Implement `alfredo/sources/base.py`**

```python
"""Types shared by the collectors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Runner = Callable[[list[str]], str]

EXCERPT_LEN = 280


@dataclass
class Candidate:
    channel_kind: str       # 'whatsapp' | 'email'
    channel_ext_id: str     # jid or domain/email
    channel_name: str
    source_ref: str         # MsgID or Gmail id
    sender: str
    ts: str                 # RFC3339 (WhatsApp) or 'YYYY-MM-DD' (Gmail)
    text: str
    excerpt: str

    @classmethod
    def from_text(cls, *, channel_kind, channel_ext_id, channel_name,
                  source_ref, sender, ts, text) -> "Candidate":
        return cls(
            channel_kind=channel_kind,
            channel_ext_id=channel_ext_id,
            channel_name=channel_name,
            source_ref=source_ref,
            sender=sender,
            ts=ts,
            text=text,
            excerpt=text[:EXCERPT_LEN],
        )
```

- [ ] **Step 5: Run the tests and verify they pass**

Run: `python -m pytest tests/test_candidate.py -v`
Expected: PASS (2 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/__init__.py alfredo/sources/base.py tests/test_candidate.py
git commit -m "feat: Candidate model + injectable Runner type"
```

---

### Task 4: WhatsApp collector (wacli)

**Files:**
- Create: `alfredo/sources/whatsapp.py`
- Create: `tests/fixtures/wacli_messages.json`
- Test: `tests/test_whatsapp_source.py`

**Interfaces:**
- Consumes: `Candidate`, `Runner`, `config.WACLI_BIN`, `alfredo.shell.run_cmd`.
- Produces:
  - `alfredo.sources.whatsapp.collect_whatsapp(ext_id, name, *, after: str | None, run: Runner = run_cmd, limit: int = 200) -> list[Candidate]`
    - Builds `["wacli","messages","list","--chat",ext_id,"--json","--asc","--limit",str(limit)]` and adds `["--after", after]` if `after` is not None.
    - Filters out `FromMe == True`, `Revoked == True` and messages with empty `Text`/`DisplayText`.
    - Uses `MsgID` as `source_ref`, `Timestamp` as `ts`, `SenderName` as `sender`, `DisplayText or Text` as text.

- [ ] **Step 1: Create fixture `tests/fixtures/wacli_messages.json`**

```json
{
  "success": true,
  "data": {
    "fts": false,
    "messages": [
      {
        "ChatJID": "120363000000000001@g.us",
        "ChatName": "Grupo Core Uno",
        "MsgID": "MSG_A",
        "SenderJID": "5490000000002@s.whatsapp.net",
        "SenderName": "Vecino Uno",
        "Timestamp": "2026-06-19T01:06:40Z",
        "FromMe": false,
        "Text": "Cuota del kiosko vence el 25/06",
        "DisplayText": "Cuota del kiosko vence el 25/06",
        "Revoked": false
      },
      {
        "ChatJID": "120363000000000001@g.us",
        "ChatName": "Grupo Core Uno",
        "MsgID": "MSG_MINE",
        "SenderJID": "120363000000000001@g.us",
        "SenderName": "me",
        "Timestamp": "2026-06-19T02:00:00Z",
        "FromMe": true,
        "Text": "ok gracias",
        "DisplayText": "ok gracias",
        "Revoked": false
      },
      {
        "ChatJID": "120363000000000001@g.us",
        "ChatName": "Grupo Core Uno",
        "MsgID": "MSG_EMPTY",
        "SenderName": "Sticker Bot",
        "Timestamp": "2026-06-19T03:00:00Z",
        "FromMe": false,
        "Text": "",
        "DisplayText": "",
        "Revoked": false
      }
    ]
  }
}
```

- [ ] **Step 2: Write the failing test — `tests/test_whatsapp_source.py`**

```python
import json

from tests.conftest import load_fixture
from alfredo.sources import whatsapp


def make_runner(captured):
    def run(args):
        captured.append(args)
        return load_fixture("wacli_messages.json")
    return run


def test_collect_whatsapp_parses_and_filters():
    captured = []
    cands = whatsapp.collect_whatsapp(
        "120363000000000001@g.us", "Grupo Core Uno",
        after="2026-06-18T00:00:00Z", run=make_runner(captured),
    )
    # Filters out FromMe and empty text → only MSG_A remains.
    assert [c.source_ref for c in cands] == ["MSG_A"]
    c = cands[0]
    assert c.channel_kind == "whatsapp"
    assert c.channel_ext_id == "120363000000000001@g.us"
    assert c.sender == "Vecino Uno"
    assert "kiosko" in c.text


def test_collect_whatsapp_passes_after_flag():
    captured = []
    whatsapp.collect_whatsapp(
        "x@g.us", "X", after="2026-06-18T00:00:00Z", run=make_runner(captured),
    )
    args = captured[0]
    assert "--after" in args
    assert args[args.index("--after") + 1] == "2026-06-18T00:00:00Z"
    assert "--chat" in args and "x@g.us" in args


def test_collect_whatsapp_no_after_omits_flag():
    captured = []
    whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=make_runner(captured))
    assert "--after" not in captured[0]


def test_collect_whatsapp_handles_null_messages():
    # wacli returns messages null for a channel with no messages in the window.
    def run(args):
        return '{"success": true, "data": {"messages": null}}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []


def test_collect_whatsapp_handles_null_data():
    def run(args):
        return '{"success": true, "data": null}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []
```

- [ ] **Step 3: Run the test and verify it fails**

Run: `python -m pytest tests/test_whatsapp_source.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.sources.whatsapp'`

- [ ] **Step 4: Implement `alfredo/sources/whatsapp.py`**

```python
"""WhatsApp collector via wacli."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner


def collect_whatsapp(
    ext_id: str,
    name: str,
    *,
    after: str | None,
    run: Runner = run_cmd,
    limit: int = 200,
) -> list[Candidate]:
    args = [
        config.WACLI_BIN, "messages", "list",
        "--chat", ext_id, "--json", "--asc", "--limit", str(limit),
    ]
    if after:
        args += ["--after", after]
    payload = json.loads(run(args))
    # wacli may return data or messages as null (channel with no messages in the window).
    data = payload.get("data") or {}
    messages = data.get("messages") or []
    out: list[Candidate] = []
    for m in messages:
        if m.get("FromMe") or m.get("Revoked"):
            continue
        text = (m.get("DisplayText") or m.get("Text") or "").strip()
        if not text:
            continue
        out.append(Candidate.from_text(
            channel_kind="whatsapp",
            channel_ext_id=ext_id,
            channel_name=name,
            source_ref=m["MsgID"],
            sender=m.get("SenderName") or m.get("SenderJID") or "?",
            ts=m["Timestamp"],
            text=text,
        ))
    return out
```

- [ ] **Step 5: Run the tests and verify they pass**

Run: `python -m pytest tests/test_whatsapp_source.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/whatsapp.py tests/fixtures/wacli_messages.json tests/test_whatsapp_source.py
git commit -m "feat: WhatsApp collector (wacli) → Candidate"
```

---

### Task 5: Gmail collector (gws-personal)

**Files:**
- Create: `alfredo/sources/gmail.py`
- Create: `tests/fixtures/gmail_list.json`
- Create: `tests/fixtures/gmail_read.json`
- Test: `tests/test_gmail_source.py`

**Interfaces:**
- Consumes: `Candidate`, `Runner`, `config.GWS_BIN`, `alfredo.shell.run_cmd`.
- Produces:
  - `alfredo.sources.gmail.collect_gmail(*, after_date: str | None, run: Runner = run_cmd, max_results: int = 50) -> list[Candidate]`
    - Lists IDs: `["gws-personal","gmail","users","messages","list","--params", <json>]` with `q` = `"in:inbox"` + `f"after:{after_date}"` if present (format `YYYY/MM/DD`).
    - For each id, reads: `["gws-personal","gmail","+read","--id",id,"--headers","--format","json"]`.
    - `channel_ext_id` = domain of `from.email` (what comes after `@`); `sender` = full email; `source_ref` = `message_id` or the id; `ts` = `date`; `text` = `f"{subject}\n\n{body_text}"`.

- [ ] **Step 1: Create fixture `tests/fixtures/gmail_list.json`**

```json
{
  "messages": [
    {"id": "g_1", "threadId": "t_1"},
    {"id": "g_2", "threadId": "t_2"}
  ],
  "nextPageToken": "x",
  "resultSizeEstimate": 2
}
```

- [ ] **Step 2: Create fixture `tests/fixtures/gmail_read.json`**

```json
{
  "thread_id": "t_1",
  "message_id": "<abc@colegio.example>",
  "from": {"name": "Secretaría", "email": "secretaria@colegio.example"},
  "to": [{"name": null, "email": "usuario@example.com"}],
  "subject": "Próximo encuentro 24/06",
  "date": "Fri, 19 Jun 2026 14:01:25 -0300",
  "body_text": "Estimadas familias, el próximo encuentro será el 24 de junio.",
  "body_html": "<p>...</p>"
}
```

- [ ] **Step 3: Write the failing test — `tests/test_gmail_source.py`**

```python
from tests.conftest import load_fixture
from alfredo.sources import gmail


def make_runner(captured):
    def run(args):
        captured.append(args)
        if "list" in args:
            return load_fixture("gmail_list.json")
        return load_fixture("gmail_read.json")
    return run


def test_collect_gmail_parses_messages():
    captured = []
    cands = gmail.collect_gmail(after_date="2026/06/01", run=make_runner(captured))
    assert len(cands) == 2
    c = cands[0]
    assert c.channel_kind == "email"
    assert c.channel_ext_id == "colegio.example"   # sender's domain
    assert c.sender == "secretaria@colegio.example"
    assert c.source_ref == "<abc@colegio.example>"
    assert c.ts == "2026-06-19"  # RFC2822 'Fri, 19 Jun 2026 ...' → YYYY-MM-DD
    assert "encuentro" in c.text.lower()
    assert "Próximo encuentro" in c.text  # subject included


def test_collect_gmail_builds_after_query():
    captured = []
    gmail.collect_gmail(after_date="2026/06/01", run=make_runner(captured))
    list_args = captured[0]
    params = list_args[list_args.index("--params") + 1]
    assert "after:2026/06/01" in params
    assert "in:inbox" in params


def test_collect_gmail_handles_null_messages():
    # gws may return messages null when the inbox has no results.
    def run(args):
        return '{"messages": null}'
    assert gmail.collect_gmail(after_date=None, run=run) == []
```

- [ ] **Step 4: Run the test and verify it fails**

Run: `python -m pytest tests/test_gmail_source.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.sources.gmail'`

- [ ] **Step 5: Implement `alfredo/sources/gmail.py`**

```python
"""Personal Gmail collector via gws-personal."""
from __future__ import annotations

import json
from email.utils import parsedate_to_datetime

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner


def _domain(email: str) -> str:
    return email.split("@", 1)[-1].lower() if "@" in email else email.lower()


def _to_date(raw: str) -> str:
    """Normalizes Gmail's RFC2822 date ('Fri, 19 Jun 2026 ...') to 'YYYY-MM-DD'.
    The email watermark has day-level granularity (Gmail `after:` is per-day),
    so we store ts as a date — consistent with what the collector expects."""
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def collect_gmail(
    *,
    after_date: str | None,
    run: Runner = run_cmd,
    max_results: int = 50,
) -> list[Candidate]:
    q = "in:inbox"
    if after_date:
        q += f" after:{after_date}"
    params = json.dumps({"userId": "me", "q": q, "maxResults": max_results})
    list_args = [config.GWS_BIN, "gmail", "users", "messages", "list", "--params", params]
    listing = json.loads(run(list_args))

    out: list[Candidate] = []
    for ref in (listing.get("messages") or []):  # gws may return messages null
        read_args = [
            config.GWS_BIN, "gmail", "+read",
            "--id", ref["id"], "--headers", "--format", "json",
        ]
        msg = json.loads(run(read_args))
        sender = (msg.get("from") or {}).get("email") or "?"
        subject = msg.get("subject") or "(no subject)"
        body = msg.get("body_text") or ""
        out.append(Candidate.from_text(
            channel_kind="email",
            channel_ext_id=_domain(sender),
            channel_name=subject[:60],
            source_ref=msg.get("message_id") or ref["id"],
            sender=sender,
            ts=_to_date(msg.get("date") or ""),
            text=f"{subject}\n\n{body}".strip(),
        ))
    return out
```

- [ ] **Step 6: Run the tests and verify they pass**

Run: `python -m pytest tests/test_gmail_source.py -v`
Expected: PASS (2 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/sources/gmail.py tests/fixtures/gmail_list.json tests/fixtures/gmail_read.json tests/test_gmail_source.py
git commit -m "feat: Gmail collector (gws-personal) → Candidate"
```

---

### Task 6: Channel seeds and discovery

**Files:**
- Create: `alfredo/seeds.py`
- Create: `alfredo/discovery.py`
- Create: `tests/fixtures/wacli_chats.json`
- Test: `tests/test_discovery.py`

**Interfaces:**
- Consumes: `db.upsert_channel`, `db.get_channel_by_ext`, `config.WACLI_BIN`, `Runner`.
- Produces:
  - `alfredo.seeds.seed_channels(conn) -> int` — upsert of the channels defined in `config.seed_channel_defs()` (which come from `~/.alfredo/alfredo.local.toml`, NOT from literals in the repo); returns how many new ones it inserted.
  - `alfredo.discovery.discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]` — lists groups (`wacli chats list --json`, kind=="group"), upserts unknown ones as `candidate`; returns the new ext_ids.

- [ ] **Step 1: Create `alfredo/seeds.py`** (reads the channels from the local config, no PII in the repo)

```python
"""Initial channel seed. The definitions (with private JIDs) live in
~/.alfredo/alfredo.local.toml → config.seed_channel_defs(), NOT in this file."""
from __future__ import annotations

from alfredo import config, db


def seed_channels(conn) -> int:
    """Upsert of the channels defined in the local config. Returns new ones inserted."""
    nuevos = 0
    for ch in config.seed_channel_defs():
        before = db.get_channel_by_ext(conn, ch["ext_id"])
        db.upsert_channel(conn, kind=ch["kind"], ext_id=ch["ext_id"],
                          name=ch["name"], tier=ch["tier"])
        if before is None:
            nuevos += 1
    return nuevos
```

The actual channel content (the recon from handoff §9: JIDs for 7mo B, Séptimo A y B, Jardín Osos, Exploradores, etc.) is written by hand into `~/.alfredo/alfredo.local.toml` at startup (see the "First startup" section), never in the repo.

- [ ] **Step 2: Create fixture `tests/fixtures/wacli_chats.json`**

```json
{
  "success": true,
  "data": [
    {"jid": "120363000000000001@g.us", "kind": "group", "name": "Grupo Core Uno"},
    {"jid": "120363000000000099@g.us", "kind": "group", "name": "Grupo Nuevo Desconocido"},
    {"jid": "5490000000001@s.whatsapp.net", "kind": "user", "name": "Un Contacto"}
  ]
}
```

- [ ] **Step 3: Write the failing test — `tests/test_discovery.py`**

```python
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
    seed_channels(conn)  # Grupo Core Uno is already core (from the test local config)

    def run(args):
        return load_fixture("wacli_chats.json")

    nuevos = discovery.discover_whatsapp_channels(conn, run=run)
    # Only the unknown group; ignores the user and the already-known one.
    assert nuevos == ["120363000000000099@g.us"]
    row = db.get_channel_by_ext(conn, "120363000000000099@g.us")
    assert row["tier"] == "candidate"
    # Does not downgrade the tier of the known one.
    assert db.get_channel_by_ext(conn, "120363000000000001@g.us")["tier"] == "core"


def test_discover_handles_null_data(tmp_db):
    conn = db.connect()
    db.init_db(conn)

    def run(args):
        return '{"success": true, "data": null}'

    assert discovery.discover_whatsapp_channels(conn, run=run) == []
```

- [ ] **Step 4: Run the test and verify it fails**

Run: `python -m pytest tests/test_discovery.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.discovery'`

- [ ] **Step 5: Implement `alfredo/discovery.py`**

```python
"""Discovery of new channels (sweep → tier candidate)."""
from __future__ import annotations

import json

from alfredo import config, db
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner


def discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]:
    payload = json.loads(run([config.WACLI_BIN, "chats", "list", "--json", "--limit", str(limit)]))
    nuevos: list[str] = []
    for chat in (payload.get("data") or []):  # data may come back null
        if chat.get("kind") != "group":
            continue
        ext_id = chat["jid"]
        if db.get_channel_by_ext(conn, ext_id) is not None:
            continue
        db.upsert_channel(conn, kind="whatsapp", ext_id=ext_id,
                          name=chat.get("name") or ext_id, tier="candidate")
        nuevos.append(ext_id)
    return nuevos
```

- [ ] **Step 6: Run the tests and verify they pass**

Run: `python -m pytest tests/test_discovery.py -v`
Expected: PASS (2 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/seeds.py alfredo/discovery.py tests/fixtures/wacli_chats.json tests/test_discovery.py
git commit -m "feat: channel seeds (recon) + discovery → tier candidate"
```

---

### Task 7: Orchestrator collector (watermark-driven)

**Files:**
- Create: `alfredo/collector.py`
- Test: `tests/test_collector.py`

**Interfaces:**
- Consumes: `db.channels_by_tier`, `db.get_watermark`, `collect_whatsapp`, `collect_gmail`, `Candidate`.
- Produces:
  - `alfredo.collector.collect_new(conn, *, run: Runner = run_cmd, seed_days: int = config.SEED_DAYS, now: datetime | None = None) -> list[Candidate]`
    - Iterates over channels with tier ∈ {core, watch}.
    - For each one it computes `after` from the watermark; if there's no watermark it uses `now - seed_days`.
    - WhatsApp: `after` = RFC3339 (`...Z`). Email: groups by channel but the Gmail query is global → for email it calls `collect_gmail` ONCE with the minimum `after_date` across email channels (format `YYYY/MM/DD`), and filters the candidates to domains of known email channels in tier core/watch.
    - Returns the combined list of Candidates.
  - `now` injectable for tests (default `datetime.now(timezone.utc)`).

- [ ] **Step 1: Write the failing test — `tests/test_collector.py`**

```python
from datetime import datetime, timezone

from alfredo import db, collector
from alfredo.seeds import seed_channels


def test_collect_new_uses_seed_window_when_no_watermark(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    # A single WhatsApp core channel to isolate.
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")

    seen_after = {}

    def fake_wa(ext_id, name, *, after, run, limit=200):
        seen_after[ext_id] = after
        from alfredo.sources.base import Candidate
        return [Candidate.from_text(channel_kind="whatsapp", channel_ext_id=ext_id,
                channel_name=name, source_ref="M1", sender="J",
                ts="2026-06-20T00:00:00Z", text="hi")]

    monkeypatch.setattr(collector, "collect_whatsapp", fake_wa)
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])

    now = datetime(2026, 6, 21, tzinfo=timezone.utc)
    cands = collector.collect_new(conn, seed_days=30, now=now)
    assert [c.source_ref for c in cands] == ["M1"]
    # after ≈ now - 30d in RFC3339.
    assert seen_after["x@g.us"].startswith("2026-05-22")


def test_collect_new_uses_watermark_when_present(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    db.set_watermark(conn, "x@g.us", "2026-06-10T12:00:00Z", "OLD")

    seen = {}

    def fake_wa(ext_id, name, *, after, run, limit=200):
        seen["after"] = after
        return []

    monkeypatch.setattr(collector, "collect_whatsapp", fake_wa)
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert seen["after"] == "2026-06-10T12:00:00Z"


def test_collect_new_skips_ignored_and_candidate(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="ig@g.us", name="IG", tier="ignored")
    db.upsert_channel(conn, kind="whatsapp", ext_id="ca@g.us", name="CA", tier="candidate")
    called = []
    monkeypatch.setattr(collector, "collect_whatsapp",
                        lambda e, n, **k: called.append(e) or [])
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert called == []  # neither ignored nor candidate get collected


def test_collect_new_email_uses_watermark_date(tmp_db, monkeypatch):
    # Regression: the email watermark is 'YYYY-MM-DD' and must be converted to
    # 'YYYY/MM/DD' for the Gmail `after:` query.
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="email", ext_id="colegio.example", name="C", tier="core")
    db.set_watermark(conn, "colegio.example", "2026-06-15", "g_old")

    seen = {}

    def fake_gmail(*, after_date, run):
        seen["after_date"] = after_date
        return []

    monkeypatch.setattr(collector, "collect_whatsapp", lambda *a, **k: [])
    monkeypatch.setattr(collector, "collect_gmail", fake_gmail)
    collector.collect_new(conn, now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert seen["after_date"] == "2026/06/15"
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `python -m pytest tests/test_collector.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.collector'`

- [ ] **Step 3: Implement `alfredo/collector.py`**

```python
"""Collection orchestrator: reads only what's new from watermarks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from alfredo import config, db
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner
from alfredo.sources.gmail import collect_gmail
from alfredo.sources.whatsapp import collect_whatsapp


def _rfc3339(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def collect_new(
    conn,
    *,
    run: Runner = run_cmd,
    seed_days: int = config.SEED_DAYS,
    now: datetime | None = None,
) -> list[Candidate]:
    now = now or datetime.now(timezone.utc)
    seed_floor = now - timedelta(days=seed_days)
    channels = db.channels_by_tier(conn, ["core", "watch"])

    out: list[Candidate] = []
    email_domains: set[str] = set()
    email_after_dates: list[str] = []

    for ch in channels:
        wm = db.get_watermark(conn, ch["ext_id"])
        if ch["kind"] == "whatsapp":
            after = wm["last_ts"] if wm and wm["last_ts"] else _rfc3339(seed_floor)
            out += collect_whatsapp(ch["ext_id"], ch["name"], after=after, run=run)
        elif ch["kind"] == "email":
            email_domains.add(ch["ext_id"])
            if wm and wm["last_ts"]:
                email_after_dates.append(wm["last_ts"])  # 'YYYY-MM-DD'
            else:
                email_after_dates.append(seed_floor.strftime("%Y-%m-%d"))

    if email_domains:
        # Gmail is queried globally; we use the oldest after and filter by known domain.
        # oldest is 'YYYY-MM-DD' (email watermark or seed_floor); [:10] is defensive
        # in case a longer timestamp ever arrives → it always takes the date.
        oldest = min(email_after_dates)
        after_q = oldest[:10].replace("-", "/")  # 'YYYY/MM/DD'
        for c in collect_gmail(after_date=after_q, run=run):
            if c.channel_ext_id in email_domains:
                out.append(c)
    return out
```

- [ ] **Step 4: Run the tests and verify they pass**

Run: `python -m pytest tests/test_collector.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/collector.py tests/test_collector.py
git commit -m "feat: watermark-driven orchestrator collector (WhatsApp + Gmail)"
```

---

### Task 8: Classifier (prompt + claude headless)

**Files:**
- Create: `alfredo/classifier_prompt.md`
- Create: `alfredo/classifier.py`
- Create: `tests/fixtures/classifier_result.json`
- Test: `tests/test_classifier.py`

**Interfaces:**
- Consumes: `Candidate`, `config.CLASSIFIER_MODEL`, `config.CLAUDE_BIN`, `config.FAMILY_MAP`, `alfredo.shell.run_cmd`.
- Produces:
  - `alfredo.classifier.Verdict` (dataclass): `source_ref: str`, `kind: str`, `status: str`, `title: str`, `detail: str | None`, `due_date: str | None`, `due_time: str | None`, `location: str | None`, `amount: str | None`, `who: str | None`, `confidence: float`, `agent_question: str | None`.
  - `alfredo.classifier.build_prompt(cands: list[Candidate], *, today: str, dismissed_hints: list[str]) -> str`.
  - `alfredo.classifier.parse_result(result_text: str) -> list[dict]` — strip markdown fences + `json.loads`.
  - `alfredo.classifier.classify(cands, *, today, dismissed_hints=(), run=run_cmd) -> list[Verdict]`
    - Command: `["claude","-p",prompt,"--output-format","json","--model",CLASSIFIER_MODEL]`, with `run_cmd(..., strip_anthropic_key=True)`.
    - Parses the envelope (`{"result": "...", "is_error": ...}`), validates `is_error == False`, parses `.result` as an array, maps to `Verdict`.
    - Rule: `kind=="uncertain"` → `status="pending_review"`; `action`/`notice` → `status="open"`; `noise` → discarded (generates no Verdict).

- [ ] **Step 1: Create `alfredo/classifier_prompt.md`** (the rubric — §5 of the handoff)

```markdown
You are Alfredo, a classifier of family messages. You decide what requires action from Ramiro.

For EACH message return an object. Categories (`kind` field):
- "action": requires something from Ramiro (pay, reply, confirm attendance, send money/photo/authorization/lunch, complete a form, show up, decide).
- "notice": has a date/relevance but does NOT explicitly request action (a school act, holiday, schedule change, event). Still extract due_date/due_time/location for the future calendar.
- "noise": chatter, stickers, off-topic, info that doesn't concern him.
- "uncertain": you're not sure. GOLDEN RULE: when in doubt, do NOT guess. Mark "uncertain" and put the concrete question in `agent_question`. Never invent an action nor discard something doubtful.

Fields per object:
{"ref": "<the given ref>", "kind": "...", "title": "<concise, imperative action>",
 "detail": "<context, optional>", "due_date": "YYYY-MM-DD|null", "due_time": "HH:MM|null",
 "location": "<place|null>", "amount": "<amount|null>", "who": "<who it applies to: child/person|null>",
 "confidence": 0.0, "agent_question": "<only if uncertain, otherwise null>"}

Temporal context: today is {{TODAY}}. Resolve relative dates ("tomorrow", "on Monday") to an absolute date.

Family map (to know who it applies to):
{{FAMILY_MAP}}

{{DISMISSED}}

OUTPUT: ONLY a valid JSON array. No markdown, no text before or after.

Messages to classify:
{{MESSAGES}}
```

- [ ] **Step 2: Create fixture `tests/fixtures/classifier_result.json`** (real envelope from `claude -p`)

```json
{
  "type": "result",
  "subtype": "success",
  "is_error": false,
  "duration_ms": 9000,
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "result": "[{\"ref\":\"MSG_A\",\"kind\":\"action\",\"title\":\"Pagar cuota kiosko\",\"detail\":null,\"due_date\":\"2026-06-25\",\"due_time\":null,\"location\":null,\"amount\":null,\"who\":\"Hijo Uno\",\"confidence\":0.95,\"agent_question\":null},{\"ref\":\"MSG_B\",\"kind\":\"noise\",\"title\":\"charla\",\"confidence\":0.99},{\"ref\":\"MSG_C\",\"kind\":\"uncertain\",\"title\":\"¿Reunión?\",\"confidence\":0.4,\"agent_question\":\"¿Aplica a alguno de los chicos?\"}]"
}
```

- [ ] **Step 3: Write the failing test — `tests/test_classifier.py`**

```python
from tests.conftest import load_fixture
from alfredo import classifier
from alfredo.sources.base import Candidate


def _cand(ref, text):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J",
        ts="2026-06-20T00:00:00Z", text=text)


def test_build_prompt_injects_context():
    prompt = classifier.build_prompt(
        [_cand("M1", "hola")], today="2026-06-21", dismissed_hints=["spam rifa"])
    assert "2026-06-21" in prompt
    assert "M1" in prompt and "hola" in prompt
    assert "spam rifa" in prompt
    assert "{{MESSAGES}}" not in prompt  # placeholders resolved


def test_parse_result_strips_markdown_fences():
    fenced = "```json\n[{\"ref\":\"M1\",\"kind\":\"noise\",\"confidence\":0.9}]\n```"
    rows = classifier.parse_result(fenced)
    assert rows[0]["ref"] == "M1"


def test_classify_maps_verdicts_and_status():
    def run(args, **kw):
        assert "--model" in args
        return load_fixture("classifier_result.json")

    verdicts = classifier.classify(
        [_cand("MSG_A", "cuota"), _cand("MSG_B", "ja"), _cand("MSG_C", "?")],
        today="2026-06-21", run=run)
    by_ref = {v.source_ref: v for v in verdicts}
    # noise is discarded → does not appear.
    assert set(by_ref) == {"MSG_A", "MSG_C"}
    assert by_ref["MSG_A"].kind == "action"
    assert by_ref["MSG_A"].status == "open"
    assert by_ref["MSG_A"].due_date == "2026-06-25"
    assert by_ref["MSG_C"].status == "pending_review"
    assert by_ref["MSG_C"].agent_question


def test_classify_raises_on_error_envelope():
    def run(args, **kw):
        return '{"is_error": true, "result": "Credit balance is too low"}'
    import pytest
    with pytest.raises(classifier.ClassifierError):
        classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)


def test_classify_chunks_large_input():
    # 120 candidates with CHUNK_SIZE=50 → 3 calls to claude -p.
    cands = [_cand(f"M{i}", "x") for i in range(120)]
    calls = []

    def run(args, **kw):
        calls.append(1)
        return '{"is_error": false, "result": "[]"}'

    classifier.classify(cands, today="2026-06-21", run=run)
    assert len(calls) == 3
```

- [ ] **Step 4: Run the test and verify it fails**

Run: `python -m pytest tests/test_classifier.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.classifier'`

- [ ] **Step 5: Implement `alfredo/classifier.py`**

```python
"""The brain: classifies candidates via headless claude -p."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner

_PROMPT = Path(__file__).parent / "classifier_prompt.md"

# kind → status of the resulting item. 'noise' is discarded.
_STATUS = {"action": "open", "notice": "open", "uncertain": "pending_review"}

CHUNK_SIZE = 50          # candidates per claude -p call (avoids giant prompts / timeout)
_CLASSIFY_TIMEOUT = 600  # seconds per chunk


class ClassifierError(Exception):
    pass


@dataclass
class Verdict:
    source_ref: str
    kind: str
    status: str
    title: str
    detail: str | None = None
    due_date: str | None = None
    due_time: str | None = None
    location: str | None = None
    amount: str | None = None
    who: str | None = None
    confidence: float = 0.0
    agent_question: str | None = None


def build_prompt(cands: list[Candidate], *, today: str, dismissed_hints) -> str:
    lines = [
        f"[{c.source_ref}] (channel: {c.channel_name}; from: {c.sender}) {c.text}"
        for c in cands
    ]
    dismissed = ""
    if dismissed_hints:
        dismissed = ("Patterns the user has already dismissed before (treat similar ones as noise):\n"
                     + "\n".join(f"- {h}" for h in dismissed_hints))
    return (_PROMPT.read_text()
            .replace("{{TODAY}}", today)
            .replace("{{FAMILY_MAP}}", config.family_map())
            .replace("{{DISMISSED}}", dismissed)
            .replace("{{MESSAGES}}", "\n".join(lines)))


def parse_result(result_text: str) -> list[dict]:
    text = result_text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    return json.loads(text.strip())


def classify(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints=(),
    run: Runner = run_cmd,
) -> list[Verdict]:
    """Classifies in chunks of CHUNK_SIZE so as not to send a giant prompt to claude -p
    (a 30-day seed can bring hundreds of messages → timeout on a single call)."""
    verdicts: list[Verdict] = []
    for i in range(0, len(cands), CHUNK_SIZE):
        verdicts += _classify_chunk(
            cands[i:i + CHUNK_SIZE], today=today,
            dismissed_hints=dismissed_hints, run=run)
    return verdicts


def _classify_chunk(
    cands: list[Candidate],
    *,
    today: str,
    dismissed_hints,
    run: Runner,
) -> list[Verdict]:
    if not cands:
        return []
    prompt = build_prompt(cands, today=today, dismissed_hints=list(dismissed_hints))
    args = [config.CLAUDE_BIN, "-p", prompt,
            "--output-format", "json", "--model", config.CLASSIFIER_MODEL]
    raw = run(args, strip_anthropic_key=True, timeout=_CLASSIFY_TIMEOUT)
    envelope = json.loads(raw)
    if envelope.get("is_error"):
        raise ClassifierError(f"claude -p failed: {envelope.get('result')!r}")
    rows = parse_result(envelope["result"])

    verdicts: list[Verdict] = []
    for r in rows:
        kind = r.get("kind", "uncertain")
        status = _STATUS.get(kind)
        if status is None:  # 'noise' → discard
            continue
        verdicts.append(Verdict(
            source_ref=r["ref"],
            kind=kind,
            status=status,
            title=r.get("title") or "(no title)",
            detail=r.get("detail"),
            due_date=r.get("due_date"),
            due_time=r.get("due_time"),
            location=r.get("location"),
            amount=r.get("amount"),
            who=r.get("who"),
            confidence=float(r.get("confidence") or 0.0),
            agent_question=r.get("agent_question"),
        ))
    return verdicts
```

Note: `run_cmd` accepts `strip_anthropic_key` as a kwarg; the fake runner in the tests must accept `**kw` (see test).

- [ ] **Step 6: Run the tests and verify they pass**

Run: `python -m pytest tests/test_classifier.py -v`
Expected: PASS (4 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier_prompt.md alfredo/classifier.py tests/fixtures/classifier_result.json tests/test_classifier.py
git commit -m "feat: headless classifier (claude -p) with action/notice/noise/uncertain rubric"
```

---

### Task 9: Store (apply verdicts, dedup, watermarks, decisions)

**Files:**
- Create: `alfredo/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `db.connect`, `db.get_channel_by_ext`, `db.set_watermark`, `Candidate`, `classifier.Verdict`.
- Produces:
  - `alfredo.store.apply_verdicts(conn, cands: list[Candidate], verdicts: list[Verdict]) -> dict` — returns `{"inserted": int, "skipped": int}`. Maps verdicts by `source_ref` to the Candidate; idempotent upsert by `(channel_id, source_ref)` (ON CONFLICT → skip, does not overwrite state edited by the user); inserts `amount/who/etc.`.
  - `alfredo.store.advance_watermarks(conn, cands: list[Candidate]) -> None` — per channel, sets the watermark to the maximum `ts` seen and its `source_ref`.
  - `alfredo.store.recent_dismissed_titles(conn, limit: int = 20) -> list[str]` — titles of `dismissed` items (to feed the classifier).
  - `alfredo.store.mark_item(conn, item_id: int, status: str) -> None` — `done`/`dismissed`; sets `done_at` and records a row in `decisions`.

- [ ] **Step 1: Write the failing test — `tests/test_store.py`**

```python
from alfredo import db, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref, ts, text="hi"):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J", ts=ts, text=text)


def test_apply_verdicts_inserts_items(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z", "pagar cuota")]
    verdicts = [Verdict(source_ref="M1", kind="action", status="open",
                        title="Pagar cuota", due_date="2026-06-25", confidence=0.9)]
    res = store.apply_verdicts(conn, cands, verdicts)
    assert res["inserted"] == 1
    row = conn.execute("SELECT * FROM items WHERE source_ref='M1'").fetchone()
    assert row["title"] == "Pagar cuota"
    assert row["status"] == "open"
    assert row["source_excerpt"] == "pagar cuota"


def test_apply_verdicts_dedups_by_source_ref(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    v = [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)]
    store.apply_verdicts(conn, cands, v)
    res2 = store.apply_verdicts(conn, cands, v)  # idempotent
    assert res2["inserted"] == 0 and res2["skipped"] == 1
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1


def test_advance_watermarks_sets_max_ts(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z"), _cand("M2", "2026-06-21T09:00:00Z")]
    store.advance_watermarks(conn, cands)
    wm = db.get_watermark(conn, "x@g.us")
    assert wm["last_ts"] == "2026-06-21T09:00:00Z"
    assert wm["last_msg_id"] == "M2"


def test_mark_item_records_decision(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z", "rifa")],
        [Verdict(source_ref="M1", kind="action", status="open", title="Rifa", confidence=0.9)])
    item_id = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_item(conn, item_id, "dismissed")
    row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "dismissed"
    dec = conn.execute("SELECT * FROM decisions WHERE item_id=?", (item_id,)).fetchone()
    assert dec["kind"] == "dismiss"
    assert "Rifa" in store.recent_dismissed_titles(conn)
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `python -m pytest tests/test_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.store'`

- [ ] **Step 3: Implement `alfredo/store.py`**

```python
"""Writing to the source of truth: items, watermarks, decisions."""
from __future__ import annotations

from alfredo import db
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate

_DECISION_KIND = {"done": "done", "dismissed": "dismiss"}


def apply_verdicts(conn, cands: list[Candidate], verdicts: list[Verdict]) -> dict:
    by_ref = {c.source_ref: c for c in cands}
    inserted = skipped = 0
    for v in verdicts:
        cand = by_ref.get(v.source_ref)
        if cand is None:
            continue
        channel = db.get_channel_by_ext(conn, cand.channel_ext_id)
        if channel is None:
            continue
        cur = conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time,
                location, amount, who, confidence, agent_question,
                source_ref, source_excerpt)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO NOTHING""",
            (channel["id"], v.kind, v.status, v.title, v.detail, v.due_date,
             v.due_time, v.location, v.amount, v.who, v.confidence,
             v.agent_question, cand.source_ref, cand.excerpt),
        )
        if cur.rowcount:
            inserted += 1
        else:
            skipped += 1
    conn.commit()
    return {"inserted": inserted, "skipped": skipped}


def advance_watermarks(conn, cands: list[Candidate]) -> None:
    latest: dict[str, Candidate] = {}
    for c in cands:
        cur = latest.get(c.channel_ext_id)
        if cur is None or c.ts > cur.ts:
            latest[c.channel_ext_id] = c
    for ext_id, c in latest.items():
        db.set_watermark(conn, ext_id, c.ts, c.source_ref)


def recent_dismissed_titles(conn, limit: int = 20) -> list[str]:
    rows = conn.execute(
        "SELECT title FROM items WHERE status='dismissed' ORDER BY updated_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [r["title"] for r in rows]


def mark_item(conn, item_id: int, status: str) -> None:
    done_at = "datetime('now')" if status == "done" else "NULL"
    conn.execute(
        f"UPDATE items SET status=?, updated_at=datetime('now'), done_at={done_at} WHERE id=?",
        (status, item_id),
    )
    row = conn.execute("SELECT channel_id FROM items WHERE id=?", (item_id,)).fetchone()
    conn.execute(
        "INSERT INTO decisions (item_id, channel_id, kind) VALUES (?,?,?)",
        (item_id, row["channel_id"] if row else None, _DECISION_KIND.get(status, status)),
    )
    conn.commit()
```

- [ ] **Step 4: Run the tests and verify they pass**

Run: `python -m pytest tests/test_store.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat: idempotent store (items dedup + watermarks + decisions)"
```

---

### Task 10: Notifier (1 note to WhatsApp)

**Files:**
- Create: `alfredo/notifier.py`
- Test: `tests/test_notifier.py`

**Interfaces:**
- Consumes: `db`, `config.OWN_JID`, `config.WACLI_BIN`, `Runner`.
- Produces:
  - `alfredo.notifier.build_digest(conn, *, today: str) -> str | None` — `None` if there's nothing new to report. If there is, it builds 1 line like `📋 3 para revisar · 1 vence mañana (Pagar cuota Club)`. Counts: `pending_review` items + `open` items with `due_date` within 2 days.
  - `alfredo.notifier.notify(conn, *, today: str, run: Runner = run_cmd) -> bool` — if `build_digest` is not None, sends `["wacli","send","text","--to",config.own_jid(),"--message",digest]` and returns True; otherwise False.

- [ ] **Step 1: Write the failing test — `tests/test_notifier.py`**

```python
from alfredo import db, notifier, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J", ts="2026-06-20T10:00:00Z", text="t")


def test_build_digest_none_when_empty(tmp_db):
    conn = _setup(tmp_db)
    assert notifier.build_digest(conn, today="2026-06-21") is None


def test_build_digest_counts_review_and_due_soon(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1"), _cand("M2")], [
        Verdict(source_ref="M1", kind="uncertain", status="pending_review",
                title="¿Reunión?", confidence=0.4, agent_question="¿quién?"),
        Verdict(source_ref="M2", kind="action", status="open",
                title="Pagar cuota Club", due_date="2026-06-22", confidence=0.9),
    ])
    digest = notifier.build_digest(conn, today="2026-06-21")
    assert "1 para revisar" in digest
    assert "vence" in digest
    assert "Club" in digest


def test_notify_sends_to_own_jid(tmp_db, local_config):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="uncertain", status="pending_review",
                title="X", confidence=0.4, agent_question="?")])
    sent = {}

    def run(args):
        sent["args"] = args
        return ""

    assert notifier.notify(conn, today="2026-06-21", run=run) is True
    assert "--to" in sent["args"]
    from alfredo import config
    own = config.own_jid()
    assert own and own in sent["args"]


def test_notify_false_when_nothing(tmp_db):
    conn = _setup(tmp_db)
    called = []
    assert notifier.notify(conn, today="2026-06-21",
                           run=lambda a: called.append(a)) is False
    assert called == []
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `python -m pytest tests/test_notifier.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.notifier'`

- [ ] **Step 3: Implement `alfredo/notifier.py`**

```python
"""Notifier: 1 note to the WhatsApp personal note per run."""
from __future__ import annotations

from datetime import date, timedelta

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

DUE_SOON_DAYS = 2


def build_digest(conn, *, today: str) -> str | None:
    today_d = date.fromisoformat(today)
    soon = (today_d + timedelta(days=DUE_SOON_DAYS)).isoformat()

    review = conn.execute(
        "SELECT count(*) FROM items WHERE status='pending_review'"
    ).fetchone()[0]

    due_rows = conn.execute(
        """SELECT title, due_date FROM items
           WHERE status='open' AND due_date IS NOT NULL
             AND due_date >= ? AND due_date <= ?
           ORDER BY due_date ASC""",
        (today, soon),
    ).fetchall()

    if not review and not due_rows:
        return None

    parts = []
    if review:
        parts.append(f"{review} para revisar")
    if due_rows:
        ejemplo = due_rows[0]["title"]
        parts.append(f"{len(due_rows)} vence pronto ({ejemplo})")
    return "📋 " + " · ".join(parts)


def notify(conn, *, today: str, run: Runner = run_cmd) -> bool:
    digest = build_digest(conn, today=today)
    if digest is None:
        return False
    run([config.WACLI_BIN, "send", "text", "--to", config.own_jid(), "--message", digest])
    return True
```

- [ ] **Step 4: Run the tests and verify they pass**

Run: `python -m pytest tests/test_notifier.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/notifier.py tests/test_notifier.py
git commit -m "feat: notifier (1 WhatsApp note with digest of pending items)"
```

---

### Task 11: CLI (run / seed / channels / items / item)

**Files:**
- Create: `alfredo/cli.py`
- Create: `alfredo/__main__.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `db`, `seeds`, `discovery`, `collector`, `classifier`, `store`, `notifier`.
- Produces:
  - `alfredo.cli.run_pipeline(conn, *, run: Runner = run_cmd, now=None, notify=True) -> dict` — orchestrates: discover → collect_new → classify (with `dismissed_hints` from store) → apply_verdicts → advance_watermarks → notify. Returns `{"candidates": n, "items": n, "notified": bool}`.
  - `alfredo.cli.main(argv=None) -> int` — argparse with subcommands:
    - `run` → `run_pipeline`.
    - `seed` → `seed_channels` + sets up the pipeline with a SEED_DAYS window (identical to `run`; the window is already the default with no watermark).
    - `channels [--tier T]` → lists channels.
    - `channels set <ext_id> <tier>` → changes tier (records a promote/ignore decision).
    - `items [--status S]` → lists items.
    - `item <id> done|dismiss` → `store.mark_item`.
  - `alfredo/__main__.py` calls `sys.exit(cli.main())`.

- [ ] **Step 1: Write the failing test — `tests/test_cli.py`**

```python
from datetime import datetime, timezone

from tests.conftest import load_fixture
from alfredo import cli, db
from alfredo.seeds import seed_channels


def test_run_pipeline_end_to_end(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000001@g.us",
                      name="Grupo Core Uno", tier="core")

    def run(args, **kw):
        if args[0].endswith("wacli") or args[0] == "wacli":
            if "messages" in args:
                return load_fixture("wacli_messages.json")
            if "chats" in args:
                return load_fixture("wacli_chats.json")
            if "send" in args:
                return ""
        if "claude" in args[0] or args[0] == "claude":
            return load_fixture("classifier_result.json")
        return "{}"

    res = cli.run_pipeline(conn, run=run,
                           now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    # MSG_A (the only valid one in the fixture) → classified as action → 1 item.
    assert res["items"] >= 1
    row = conn.execute("SELECT count(*) FROM items").fetchone()[0]
    assert row >= 1


def test_main_seed_then_channels_filters_by_tier(tmp_db, local_config, capsys):
    assert cli.main(["seed", "--no-run"]) == 0
    cli.main(["channels", "--tier", "core"])
    out = capsys.readouterr().out
    # The --tier core filter must show core channels and NOT the candidate ones.
    assert "Grupo Core Uno" in out
    assert "Grupo Candidato" not in out


def test_main_channels_set_promotes_tier(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="120363000000000099@g.us",
                      name="Nuevo", tier="candidate")
    assert cli.main(["channels", "set", "120363000000000099@g.us", "core"]) == 0
    assert db.connect().execute(
        "SELECT tier FROM channels WHERE ext_id='120363000000000099@g.us'"
    ).fetchone()[0] == "core"


def test_main_item_dismiss(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, source_ref) "
        "VALUES (1,'action','open','T','M1')")
    conn.commit()
    assert cli.main(["item", "1", "dismiss"]) == 0
    assert db.connect().execute(
        "SELECT status FROM items WHERE id=1").fetchone()[0] == "dismissed"
```

- [ ] **Step 2: Run the test and verify it fails**

Run: `python -m pytest tests/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.cli'`

- [ ] **Step 3: Implement `alfredo/cli.py`**

```python
"""Alfredo CLI: run | seed | channels | items | item."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone

from alfredo import classifier, collector, db, discovery, notifier, store
from alfredo.seeds import seed_channels
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_VALID_TIERS = {"core", "watch", "candidate", "ignored"}


def run_pipeline(conn, *, run: Runner = run_cmd, now=None, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")

    discovery.discover_whatsapp_channels(conn, run=run)
    cands = collector.collect_new(conn, run=run, now=now)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run)
    res = store.apply_verdicts(conn, cands, verdicts)
    store.advance_watermarks(conn, cands)
    notified = notifier.notify(conn, today=today, run=run) if notify else False
    return {"candidates": len(cands), "items": res["inserted"], "notified": notified}


def _cmd_run(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    res = run_pipeline(conn, notify=not args.no_notify)
    print(f"candidatos={res['candidates']} items_nuevos={res['items']} "
          f"notificado={res['notified']}")
    return 0


def _cmd_seed(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    nuevos = seed_channels(conn)
    print(f"canales sembrados (nuevos): {nuevos}")
    if not args.no_run:
        res = run_pipeline(conn, notify=not args.no_notify)
        print(f"seed run: candidatos={res['candidates']} items_nuevos={res['items']}")
    return 0


def _cmd_channels(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.action == "set":
        if args.set_tier not in _VALID_TIERS:
            print(f"tier inválido: {args.set_tier}")
            return 2
        conn.execute("UPDATE channels SET tier=?, updated_at=datetime('now') WHERE ext_id=?",
                     (args.set_tier, args.ext_id))
        conn.commit()
        print(f"{args.ext_id} → {args.set_tier}")
        return 0
    tiers = [args.tier] if args.tier else list(_VALID_TIERS)
    for r in db.channels_by_tier(conn, tiers):
        print(f"[{r['tier']:<10}] {r['kind']:<8} {r['ext_id']}  {r['name']}")
    return 0


def _cmd_items(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.status:
        rows = conn.execute("SELECT * FROM items WHERE status=? ORDER BY due_date",
                            (args.status,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM items WHERE status IN ('pending_review','open') "
            "ORDER BY due_date").fetchall()
    for r in rows:
        due = f" vence {r['due_date']}" if r["due_date"] else ""
        q = f"  ❓ {r['agent_question']}" if r["agent_question"] else ""
        print(f"#{r['id']} [{r['status']}] {r['kind']}: {r['title']}{due}{q}")
    return 0


def _cmd_item(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    if args.action not in ("done", "dismiss"):
        print("acción inválida (done|dismiss)")
        return 2
    status = "done" if args.action == "done" else "dismissed"
    store.mark_item(conn, args.id, status)
    print(f"item #{args.id} → {status}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="alfredo")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("run", help="corre el pipeline")
    pr.add_argument("--no-notify", action="store_true")
    pr.set_defaults(func=_cmd_run)

    ps = sub.add_parser("seed", help="siembra canales y corre la ventana inicial")
    ps.add_argument("--no-run", action="store_true")
    ps.add_argument("--no-notify", action="store_true")
    ps.set_defaults(func=_cmd_seed)

    pc = sub.add_parser("channels", help="lista o cambia tier de canales")
    pc.add_argument("action", nargs="?", choices=["set"], default=None)
    pc.add_argument("ext_id", nargs="?", default=None)
    pc.add_argument("set_tier", nargs="?", default=None)   # tier for `channels set <ext> <tier>`
    pc.add_argument("--tier", dest="tier", default=None)   # filter for listing
    pc.set_defaults(func=_cmd_channels)

    pi = sub.add_parser("items", help="lista items")
    pi.add_argument("--status", default=None)
    pi.set_defaults(func=_cmd_items)

    pit = sub.add_parser("item", help="marca un item done|dismiss")
    pit.add_argument("id", type=int)
    pit.add_argument("action", choices=["done", "dismiss"])
    pit.set_defaults(func=_cmd_item)

    args = p.parse_args(argv)
    return args.func(args)
```

Note about the `channels` parser: the tier for `channels set <ext_id> <tier>` uses the positional `set_tier`, and the listing filter uses the `--tier` flag (dest `tier`). They are **deliberately distinct dests** — if they shared a dest, argparse would overwrite the flag's value with the positional's default and `channels --tier core` would resolve to `None` (broken filter, verified). `set` reads `args.set_tier`; listing reads `args.tier`.

- [ ] **Step 4: Create `alfredo/__main__.py`**

```python
import sys

from alfredo.cli import main

if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Run the tests and verify they pass**

Run: `python -m pytest tests/test_cli.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Run the whole suite**

Run: `python -m pytest -v`
Expected: PASS (all tests from tasks 1–11)

- [ ] **Step 7: Commit**

```bash
git add alfredo/cli.py alfredo/__main__.py tests/test_cli.py
git commit -m "feat: CLI (run/seed/channels/items/item) wiring the pipeline"
```

---

### Task 12: Cron wrapper and hookup to the LaunchAgent

**Files:**
- Create: `scripts/alfredo-cron.sh`
- Modify: `~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist` (changes ProgramArguments to call the wrapper)

**Interfaces:**
- Consumes: `python -m alfredo run`, `wacli sync --once`.
- Produces: `scripts/alfredo-cron.sh` that runs the sync and, once finished, Alfredo.

**Note:** this task touches infra that already works. Back up the plist beforehand and verify manually.

- [ ] **Step 1: Create `scripts/alfredo-cron.sh`**

```bash
#!/usr/bin/env bash
# Alfredo's cadence: WhatsApp sync and, once finished, a pipeline run.
# Invoked by the LaunchAgent com.ramiroaraujo.wacli-sync at 13:00 and 21:00.
set -uo pipefail

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
LOG="$HOME/.wacli/sync-cron.log"

echo "[alfredo-cron $(date -u +%FT%TZ)] sync start" >>"$LOG"
/opt/homebrew/bin/wacli sync --once --idle-exit 20s --max-reconnect 3m >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] sync done, running alfredo" >>"$LOG"

cd "$ALFREDO_DIR" || exit 1
# ANTHROPIC_API_KEY is removed inside the classifier; we keep it clean here anyway.
/opt/homebrew/bin/python3 -m alfredo run >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] alfredo done (exit $?)" >>"$LOG"
```

- [ ] **Step 2: Make it executable**

Run: `chmod +x /Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh`
Expected: no output (success)

- [ ] **Step 3: Manual smoke test of the wrapper (no cron)**

Run: `bash /Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh && tail -20 ~/.wacli/sync-cron.log`
Expected: the log shows `sync start`, `sync done`, `alfredo done (exit 0)`.

- [ ] **Step 4: Back up the existing plist**

Run: `cp ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist.bak`
Expected: no output (success)

- [ ] **Step 5: Replace the plist's `ProgramArguments` to call the wrapper**

Edit `~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist`: replace the current `ProgramArguments` block (the 8 `<string>` entries of `wacli sync …`) with:

```xml
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh</string>
    </array>
```

Leave `StartCalendarInterval`, `RunAtLoad`, `StandardOutPath`, `StandardErrorPath` intact.

- [ ] **Step 6: Reload the LaunchAgent**

Run:
```bash
launchctl unload ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist
launchctl load ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist
launchctl list | grep wacli-sync
```
Expected: `com.ramiroaraujo.wacli-sync` appears in the list (loaded).

- [ ] **Step 7: Manual trigger of the LaunchAgent to validate end-to-end**

Run: `launchctl start com.ramiroaraujo.wacli-sync && sleep 5 && tail -30 ~/.wacli/sync-cron.log`
Expected: the log shows a complete run (sync + alfredo). Verify items with `cd /Users/ramiroaraujo/Development/alfredo && python3 -m alfredo items`.

- [ ] **Step 8: Commit**

```bash
git add scripts/alfredo-cron.sh
git commit -m "feat: cron wrapper (sync → alfredo) hooked up to the LaunchAgent"
```

---

## First startup (post-implementation)

**Step 0 — create the local config with the private data** (outside the repo, never tracked).
Write `~/.alfredo/alfredo.local.toml` with the own JID, the family map and the recon channels.
**The real values (JIDs, names, domains) come from HANDOFF.md §9 and the family map §9** — they are not reproduced here so as not to duplicate PII in a tracked file. Structure:

```toml
own_jid = "<your-number>@s.whatsapp.net"

family_map = """
<family map from HANDOFF.md §9: which child goes to which grade/school>
"""

# One [[channels]] block per channel (core/watch/candidate), JIDs from HANDOFF.md §9:
[[channels]]
kind = "whatsapp"        # or "email"
ext_id = "<jid or domain>"
name = "<readable name>"
tier = "core"            # core | watch | candidate | ignored
# … repeat for each recon channel …
```

> The real file was already created at `~/.alfredo/alfredo.local.toml` with the 10 recon channels during the implementation session. Verify/adjust before the first run.

**Step 1 — seed + initial run** (sweep of the last month):

```bash
cd /Users/ramiroaraujo/Development/alfredo
.venv/bin/python -m alfredo seed                 # seeds channels from the toml + runs a 30-day window
.venv/bin/python -m alfredo items                # review what was distilled
.venv/bin/python -m alfredo channels --tier candidate   # triage of new channels
.venv/bin/python -m alfredo channels set <jid> core     # promote the ones that matter
```

From there on, the incremental runs (2x/day) are triggered by the LaunchAgent.

---

## Self-Review (author's checklist)

**Spec coverage (HANDOFF.md):**
- §3 pipeline `collector → classifier → store → notifier` → Tasks 4–11. ✓
- §4 data model (channels/items/watermarks/decisions) → Task 2 schema. ✓
- §5 classifier rubric (action/notice/noise/uncertain, golden rule) → Task 8 prompt + mapping. ✓
- §6 triage and lifecycle (pending_review→open→done; dismissed; candidate channels) → Tasks 6 (discovery), 9 (mark_item/decisions), 11 (CLI channels/item). ✓
- §7 notification (1 WhatsApp note) → Task 10. ✓
- §8 Phase 1 + seed of the last month → Task 11 (seed) + the "First startup" section. ✓
- §9 channel inventory (core + candidates) → Task 6 seeds. ✓
- §10 verified tooling (wacli/gws/claude) → de-risked in session; exact commands in Tasks 4/5/8/10. ✓
- Watermark / "only what's new" / dedup by (channel_id, source_ref) → Tasks 7 + 9. ✓
- Learning (consulting decisions) → MVP version: `recent_dismissed_titles` feeds the classifier (Task 8/9/11). Full pattern-matching is left as a future improvement (documented).

**Deferred to Phase 2 (consistent with handoff §8):** `wacli sync --follow --webhook` listener, command chat, review UI, calendar from `notice`, fine-grained identification of senders from the other schools (Escuela del Sol, Jardín de los Cerezos) and confirmation of missing JIDs (Hermanos, Cuerpo A) — resolved by triage at runtime.

**Type consistency:** `Candidate` (fields), `Verdict` (fields + status mapping), `Runner` and the signatures of `collect_whatsapp(ext_id,name,*,after,run,limit)` / `collect_gmail(*,after_date,run,max_results)` / `classify(...,run)` / `apply_verdicts(conn,cands,verdicts)` consistent across tasks. Test fakes accept `**kw` where the real one receives `strip_anthropic_key`. ✓

**Placeholders:** no TODO/TBD; all the code and commands are complete. The prompt's `{{...}}` are markers that `build_prompt` resolves (tested). ✓

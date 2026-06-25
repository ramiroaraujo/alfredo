# Alfredo — Fase 1 (MVP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Construir el pipeline batch `collector → classifier → store → notifier` que, 2x/día tras el `wacli sync`, destila WhatsApp + Gmail personal en una task list de pendientes en SQLite y manda 1 nota a WhatsApp.

**Architecture:** Paquete Python (`alfredo/`) corrible con `python -m alfredo`. Cada borde externo (wacli, gws-personal, claude) se invoca por subprocess detrás de un `runner` inyectable, así los tests corren con fixtures sin tocar red ni CLIs. SQLite (stdlib `sqlite3`) es el source of truth: canales, items, watermarks, decisions. El classifier es una corrida headless de `claude -p` (Sonnet 4.6) que devuelve un array JSON de veredictos. El collector lee solo lo nuevo desde watermarks; el store hace upsert idempotente y dedup; el notifier manda 1 sola nota a la "nota personal" del usuario.

**Tech Stack:** Python 3.14 (solo stdlib en runtime: `sqlite3`, `subprocess`, `json`, `datetime`, `argparse`, `dataclasses`), `pytest` (dev), CLIs externas `wacli`, `gws-personal`, `claude`.

## Global Constraints

- Todo el código vive en `/Users/ramiroaraujo/Development/alfredo`. No escribir fuera de ahí.
- Idioma del proyecto: español (Argentina). Mezcla ES/EN OK en código/comentarios.
- Runtime sin dependencias de terceros: solo stdlib de Python. `pytest` es dev-only.
- **El classifier DEBE invocar `claude` con `ANTHROPIC_API_KEY` removido del env** — si no, el headless cae en la cuenta API sin crédito ("Credit balance is too low"). Verificado en sesión.
- Modelo del classifier: `claude-sonnet-4-6` (constante `CLASSIFIER_MODEL`).
- gws SIEMPRE vía wrapper `gws-personal` (nunca `gws` directo). Su stdout trae una línea de log en stderr (`Using keyring backend: keyring`) → capturar solo stdout.
- **Privacidad (estándar del proyecto, HANDOFF.md:7 / README "No publicar"):** ningún dato familiar privado (JID propio, mapa familiar, JIDs de grupos, nombres de hijos) va en código trackeado por git. Todo eso vive en un archivo local **fuera del repo**: `~/.alfredo/alfredo.local.toml` (override con env `ALFREDO_LOCAL_CONFIG`), parseado con `tomllib` (stdlib). `config.py` lo carga con `load_local()` y expone `own_jid()`, `family_map()`, `seed_channel_defs()`. Si el archivo no existe, devuelven vacío (no falla al importar — clave para tests).
- JID propio (target de notificación, "message yourself"): `5490000000000@s.whatsapp.net` — vive en `alfredo.local.toml`, NO en el repo.
- LaunchAgent existente `com.ramiroaraujo.wacli-sync` corre `wacli sync --once --idle-exit 20s --max-reconnect 3m` a las 13:00 y 21:00, `RunAtLoad=false`, log en `~/.wacli/sync-cron.log`.
- Regla de oro del classifier: **ante la duda, no adivina** → `dudoso` con `agent_question`, nunca confirma ni descarta.
- El "hecho" de un pendiente es una acción puntual del usuario (no auto-cerrar).
- Estado de Alfredo (DB) vive en `~/.alfredo/alfredo.db` (override con env `ALFREDO_HOME`). Nunca commitear la DB.

## File Structure

```
alfredo/
  pyproject.toml                 # metadata + pytest config; sin deps de runtime
  .gitignore                     # .venv, __pycache__, *.db, data local
  alfredo/
    __init__.py
    __main__.py                  # python -m alfredo → cli.main()
    config.py                    # paths, constantes (OWN_JID, modelo, SEED_DAYS, family map)
    seeds.py                     # seed de canales core/candidate (WhatsApp JIDs + dominios email)
    shell.py                     # run_cmd(): subprocess wrapper + ShellError; strip de ANTHROPIC_API_KEY
    db.py                        # conexión sqlite, init_db(), upserts, queries
    schema.sql                   # DDL (channels, items, watermarks, decisions)
    sources/
      __init__.py
      base.py                    # dataclass Candidate; tipo Runner
      whatsapp.py                # collect_whatsapp(): wacli messages/chats → Candidate
      gmail.py                   # collect_gmail(): gws-personal gmail → Candidate
    discovery.py                 # descubre canales nuevos → upsert tier='candidate'
    collector.py                 # orquesta sources desde watermarks → list[Candidate]
    classifier_prompt.md         # rúbrica + family map (el "cerebro")
    classifier.py                # build_prompt(), classify() vía claude -p, parse veredictos
    store.py                     # apply_verdicts(): items upsert + dedup + watermark advance + decisions
    notifier.py                  # build_digest(), notify() → 1 nota wacli
    cli.py                       # argparse: run | seed | channels | items | item
  scripts/
    alfredo-cron.sh              # wacli sync --once … && python -m alfredo run
  tests/
    conftest.py                  # fixtures: db temporal, runner fake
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

Cada archivo tiene una responsabilidad: `shell` aísla subprocess; `sources/*` parsean una sola CLI a `Candidate`; `collector` decide *qué* leer según watermarks/tiers; `classifier` es texto→veredictos; `store` es la única escritura de items; `notifier` la única salida a WhatsApp; `cli` cablea todo.

---

### Task 1: Scaffold del paquete, config y shell runner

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
- Consumes: nada (primera tarea).
- Produces:
  - `alfredo.config`: `ALFREDO_HOME: Path`, `DB_PATH: Path`, `CLASSIFIER_MODEL: str = "claude-sonnet-4-6"`, `SEED_DAYS: int = 30`, `WACLI_BIN="wacli"`, `GWS_BIN="gws-personal"`, `CLAUDE_BIN="claude"`.
  - **Datos privados vía archivo local** (NO literales en el repo): `config.load_local() -> dict` (lee `~/.alfredo/alfredo.local.toml` con `tomllib`, `{}` si falta), y los accessors `config.own_jid() -> str`, `config.family_map() -> str`, `config.seed_channel_defs() -> list[dict]`. Resuelven el path leyendo `ALFREDO_HOME`/`ALFREDO_LOCAL_CONFIG` **en cada llamada** (para que el monkeypatch de tests funcione).
  - `alfredo.shell.ShellError(Exception)` con `.args_list`, `.returncode`, `.stderr`.
  - `alfredo.shell.run_cmd(args: list[str], *, strip_anthropic_key: bool = False, input_text: str | None = None, timeout: int = 300) -> str` — devuelve stdout; levanta `ShellError` si returncode != 0.

- [ ] **Step 1: Crear `pyproject.toml`**

```toml
[project]
name = "alfredo"
version = "0.1.0"
description = "Mayordomo familiar: destila WhatsApp + Gmail en una task list"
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

- [ ] **Step 2: Crear `.gitignore`**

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

- [ ] **Step 3: Crear `alfredo/__init__.py`**

```python
"""Alfredo — mayordomo familiar (Fase 1 MVP)."""

__version__ = "0.1.0"
```

- [ ] **Step 4: Crear `alfredo/config.py`**

Sin PII en el repo: el JID propio, el mapa familiar y los seeds de canales viven en `~/.alfredo/alfredo.local.toml` (fuera del repo), cargado con `tomllib`. Los accessors resuelven el path en cada llamada para que el monkeypatch de `ALFREDO_HOME` en tests funcione.

```python
"""Constantes y paths de Alfredo. Los datos familiares privados NO viven acá:
están en ~/.alfredo/alfredo.local.toml (fuera del repo), cargado con load_local()."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

ALFREDO_HOME = Path(os.environ.get("ALFREDO_HOME", Path.home() / ".alfredo"))
DB_PATH = ALFREDO_HOME / "alfredo.db"

# Binarios externos (overridables por env, útil en tests/CI).
WACLI_BIN = os.environ.get("ALFREDO_WACLI_BIN", "wacli")
GWS_BIN = os.environ.get("ALFREDO_GWS_BIN", "gws-personal")
CLAUDE_BIN = os.environ.get("ALFREDO_CLAUDE_BIN", "claude")

# Classifier.
CLASSIFIER_MODEL = "claude-sonnet-4-6"

# Seed inicial: barrer el último mes.
SEED_DAYS = 30


def _local_config_path() -> Path:
    override = os.environ.get("ALFREDO_LOCAL_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo.local.toml"


def load_local() -> dict:
    """Carga el config local (PII). Devuelve {} si no existe."""
    path = _local_config_path()
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text())


def own_jid() -> str:
    """JID propio para la nota personal ('message yourself')."""
    return load_local().get("own_jid", "")


def family_map() -> str:
    """Mapa familiar inyectado al classifier (a quién aplica cada cosa)."""
    return load_local().get("family_map", "")


def seed_channel_defs() -> list[dict]:
    """Definiciones de canales seed (kind/ext_id/name/tier) del config local."""
    return load_local().get("channels", [])
```

- [ ] **Step 5: Escribir el test que falla — `tests/test_shell.py`**

```python
import pytest

from alfredo import shell


def test_run_cmd_returns_stdout():
    out = shell.run_cmd(["printf", "hola"])
    assert out == "hola"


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

- [ ] **Step 6: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_shell.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.shell'`

- [ ] **Step 7: Implementar `alfredo/shell.py`**

```python
"""Wrapper de subprocess: única puerta a las CLIs externas."""
from __future__ import annotations

import os
import subprocess


class ShellError(Exception):
    def __init__(self, args_list: list[str], returncode: int, stderr: str):
        self.args_list = args_list
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"{args_list[0]} salió con {returncode}: {stderr.strip()[:300]}")


def run_cmd(
    args: list[str],
    *,
    strip_anthropic_key: bool = False,
    input_text: str | None = None,
    timeout: int = 300,
) -> str:
    """Corre `args`, devuelve stdout. Levanta ShellError si returncode != 0."""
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

- [ ] **Step 8: Crear `tests/conftest.py` (fixtures compartidas)**

```python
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
```

- [ ] **Step 9: Crear `tests/test_config.py` (carga del config local)**

```python
from alfredo import config


def test_accessors_empty_when_no_local_file(tmp_db):
    # tmp_db apunta ALFREDO_HOME a un tmp sin alfredo.local.toml.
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

- [ ] **Step 10: Correr los tests y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_shell.py tests/test_config.py -v`
Expected: PASS (6 passed)

- [ ] **Step 11: Commit**

```bash
git add pyproject.toml .gitignore alfredo/__init__.py alfredo/config.py alfredo/shell.py tests/conftest.py tests/test_shell.py tests/test_config.py
git commit -m "feat: scaffold paquete alfredo + config (PII en local toml) + shell runner"
```

---

### Task 2: Schema SQLite y capa db

**Files:**
- Create: `alfredo/schema.sql`
- Create: `alfredo/db.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Consumes: `alfredo.config.DB_PATH`.
- Produces:
  - `alfredo.db.connect() -> sqlite3.Connection` (row_factory = Row; foreign_keys ON).
  - `alfredo.db.init_db(conn) -> None` (idempotente, corre `schema.sql`).
  - `alfredo.db.upsert_channel(conn, *, kind, ext_id, name, tier) -> int` (devuelve channel_id; no pisa tier existente).
  - `alfredo.db.get_channel_by_ext(conn, ext_id) -> sqlite3.Row | None`.
  - `alfredo.db.channels_by_tier(conn, tiers: list[str]) -> list[sqlite3.Row]`.
  - `alfredo.db.get_watermark(conn, channel_ext_id) -> sqlite3.Row | None`.
  - `alfredo.db.set_watermark(conn, channel_ext_id, last_ts, last_msg_id) -> None`.

- [ ] **Step 1: Crear `alfredo/schema.sql`**

```sql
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
  kind           TEXT NOT NULL,         -- 'accion' | 'aviso'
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
  source_ref     TEXT NOT NULL,         -- MsgID de wacli o id de Gmail
  source_excerpt TEXT,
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
```

- [ ] **Step 2: Escribir el test que falla — `tests/test_db.py`**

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
    db.init_db(conn)  # no debe explotar
    assert conn.execute("SELECT count(*) FROM channels").fetchone()[0] == 0


def test_upsert_channel_inserts_then_returns_same_id(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cid = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    again = db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X2", tier="watch")
    assert cid == again
    row = db.get_channel_by_ext(conn, "x@g.us")
    assert row["tier"] == "core"  # no pisa tier existente
    assert row["name"] == "X2"    # sí actualiza nombre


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

- [ ] **Step 3: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_db.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.db'`

- [ ] **Step 4: Implementar `alfredo/db.py`**

```python
"""Capa de acceso a SQLite (source of truth)."""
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
```

- [ ] **Step 5: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_db.py -v`
Expected: PASS (5 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py tests/test_db.py
git commit -m "feat: schema SQLite + capa db (channels, items, watermarks, decisions)"
```

---

### Task 3: Modelo Candidate y tipo Runner

**Files:**
- Create: `alfredo/sources/__init__.py`
- Create: `alfredo/sources/base.py`
- Test: `tests/test_candidate.py`

**Interfaces:**
- Consumes: nada.
- Produces:
  - `alfredo.sources.base.Candidate` (dataclass) con campos: `channel_kind: str`, `channel_ext_id: str`, `channel_name: str`, `source_ref: str`, `sender: str`, `ts: str`, `text: str`, `excerpt: str`.
  - `alfredo.sources.base.Candidate.from_text(...)` helper que recorta `excerpt` a 280 chars.
  - `alfredo.sources.base.Runner` = `Callable[[list[str]], str]` (alias de tipo). Default = `alfredo.shell.run_cmd`.

- [ ] **Step 1: Crear `alfredo/sources/__init__.py`** (vacío)

```python
```

- [ ] **Step 2: Escribir el test que falla — `tests/test_candidate.py`**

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
        text="corto",
    )
    assert c.excerpt == "corto"
```

- [ ] **Step 3: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_candidate.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.sources.base'`

- [ ] **Step 4: Implementar `alfredo/sources/base.py`**

```python
"""Tipos compartidos por los collectors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Runner = Callable[[list[str]], str]

EXCERPT_LEN = 280


@dataclass
class Candidate:
    channel_kind: str       # 'whatsapp' | 'email'
    channel_ext_id: str     # jid o dominio/email
    channel_name: str
    source_ref: str         # MsgID o id de Gmail
    sender: str
    ts: str                 # RFC3339 (WhatsApp) o 'YYYY-MM-DD' (Gmail)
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

- [ ] **Step 5: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_candidate.py -v`
Expected: PASS (2 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/__init__.py alfredo/sources/base.py tests/test_candidate.py
git commit -m "feat: modelo Candidate + tipo Runner inyectable"
```

---

### Task 4: Collector de WhatsApp (wacli)

**Files:**
- Create: `alfredo/sources/whatsapp.py`
- Create: `tests/fixtures/wacli_messages.json`
- Test: `tests/test_whatsapp_source.py`

**Interfaces:**
- Consumes: `Candidate`, `Runner`, `config.WACLI_BIN`, `alfredo.shell.run_cmd`.
- Produces:
  - `alfredo.sources.whatsapp.collect_whatsapp(ext_id, name, *, after: str | None, run: Runner = run_cmd, limit: int = 200) -> list[Candidate]`
    - Construye `["wacli","messages","list","--chat",ext_id,"--json","--asc","--limit",str(limit)]` y agrega `["--after", after]` si `after` no es None.
    - Filtra `FromMe == True`, `Revoked == True` y mensajes con `Text`/`DisplayText` vacío.
    - Usa `MsgID` como `source_ref`, `Timestamp` como `ts`, `SenderName` como `sender`, `DisplayText or Text` como texto.

- [ ] **Step 1: Crear fixture `tests/fixtures/wacli_messages.json`**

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

- [ ] **Step 2: Escribir el test que falla — `tests/test_whatsapp_source.py`**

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
    # Filtra FromMe y texto vacío → queda solo MSG_A.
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
    # wacli devuelve messages null para un canal sin mensajes en la ventana.
    def run(args):
        return '{"success": true, "data": {"messages": null}}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []


def test_collect_whatsapp_handles_null_data():
    def run(args):
        return '{"success": true, "data": null}'
    assert whatsapp.collect_whatsapp("x@g.us", "X", after=None, run=run) == []
```

- [ ] **Step 3: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_whatsapp_source.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.sources.whatsapp'`

- [ ] **Step 4: Implementar `alfredo/sources/whatsapp.py`**

```python
"""Collector de WhatsApp vía wacli."""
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
    # wacli puede devolver data o messages como null (canal sin mensajes en la ventana).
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

- [ ] **Step 5: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_whatsapp_source.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Commit**

```bash
git add alfredo/sources/whatsapp.py tests/fixtures/wacli_messages.json tests/test_whatsapp_source.py
git commit -m "feat: collector WhatsApp (wacli) → Candidate"
```

---

### Task 5: Collector de Gmail (gws-personal)

**Files:**
- Create: `alfredo/sources/gmail.py`
- Create: `tests/fixtures/gmail_list.json`
- Create: `tests/fixtures/gmail_read.json`
- Test: `tests/test_gmail_source.py`

**Interfaces:**
- Consumes: `Candidate`, `Runner`, `config.GWS_BIN`, `alfredo.shell.run_cmd`.
- Produces:
  - `alfredo.sources.gmail.collect_gmail(*, after_date: str | None, run: Runner = run_cmd, max_results: int = 50) -> list[Candidate]`
    - Lista IDs: `["gws-personal","gmail","users","messages","list","--params", <json>]` con `q` = `"in:inbox"` + `f"after:{after_date}"` si hay (formato `YYYY/MM/DD`).
    - Por cada id, lee: `["gws-personal","gmail","+read","--id",id,"--headers","--format","json"]`.
    - `channel_ext_id` = dominio del `from.email` (lo de después de `@`); `sender` = email completo; `source_ref` = `message_id` o el id; `ts` = `date`; `text` = `f"{subject}\n\n{body_text}"`.

- [ ] **Step 1: Crear fixture `tests/fixtures/gmail_list.json`**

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

- [ ] **Step 2: Crear fixture `tests/fixtures/gmail_read.json`**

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

- [ ] **Step 3: Escribir el test que falla — `tests/test_gmail_source.py`**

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
    assert c.channel_ext_id == "colegio.example"   # dominio del remitente
    assert c.sender == "secretaria@colegio.example"
    assert c.source_ref == "<abc@colegio.example>"
    assert c.ts == "2026-06-19"  # RFC2822 'Fri, 19 Jun 2026 ...' → YYYY-MM-DD
    assert "encuentro" in c.text.lower()
    assert "Próximo encuentro" in c.text  # subject incluido


def test_collect_gmail_builds_after_query():
    captured = []
    gmail.collect_gmail(after_date="2026/06/01", run=make_runner(captured))
    list_args = captured[0]
    params = list_args[list_args.index("--params") + 1]
    assert "after:2026/06/01" in params
    assert "in:inbox" in params


def test_collect_gmail_handles_null_messages():
    # gws puede devolver messages null cuando el inbox no tiene resultados.
    def run(args):
        return '{"messages": null}'
    assert gmail.collect_gmail(after_date=None, run=run) == []
```

- [ ] **Step 4: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_gmail_source.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.sources.gmail'`

- [ ] **Step 5: Implementar `alfredo/sources/gmail.py`**

```python
"""Collector de Gmail personal vía gws-personal."""
from __future__ import annotations

import json
from email.utils import parsedate_to_datetime

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner


def _domain(email: str) -> str:
    return email.split("@", 1)[-1].lower() if "@" in email else email.lower()


def _to_date(raw: str) -> str:
    """Normaliza la fecha RFC2822 de Gmail ('Fri, 19 Jun 2026 ...') a 'YYYY-MM-DD'.
    El watermark de email es de granularidad de día (Gmail `after:` es por día),
    así que guardamos ts como fecha — coherente con lo que espera el collector."""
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
    for ref in (listing.get("messages") or []):  # gws puede devolver messages null
        read_args = [
            config.GWS_BIN, "gmail", "+read",
            "--id", ref["id"], "--headers", "--format", "json",
        ]
        msg = json.loads(run(read_args))
        sender = (msg.get("from") or {}).get("email") or "?"
        subject = msg.get("subject") or "(sin asunto)"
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

- [ ] **Step 6: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_gmail_source.py -v`
Expected: PASS (2 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/sources/gmail.py tests/fixtures/gmail_list.json tests/fixtures/gmail_read.json tests/test_gmail_source.py
git commit -m "feat: collector Gmail (gws-personal) → Candidate"
```

---

### Task 6: Seeds de canales y descubrimiento

**Files:**
- Create: `alfredo/seeds.py`
- Create: `alfredo/discovery.py`
- Create: `tests/fixtures/wacli_chats.json`
- Test: `tests/test_discovery.py`

**Interfaces:**
- Consumes: `db.upsert_channel`, `db.get_channel_by_ext`, `config.WACLI_BIN`, `Runner`.
- Produces:
  - `alfredo.seeds.seed_channels(conn) -> int` — upsert de los canales definidos en `config.seed_channel_defs()` (que vienen de `~/.alfredo/alfredo.local.toml`, NO de literales en el repo); devuelve cuántos insertó nuevos.
  - `alfredo.discovery.discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]` — lista grupos (`wacli chats list --json`, kind=="group"), upsert como `candidate` los desconocidos; devuelve ext_ids nuevos.

- [ ] **Step 1: Crear `alfredo/seeds.py`** (lee los canales del config local, sin PII en el repo)

```python
"""Seed inicial de canales. Las definiciones (con JIDs privados) viven en
~/.alfredo/alfredo.local.toml → config.seed_channel_defs(), NO en este archivo."""
from __future__ import annotations

from alfredo import config, db


def seed_channels(conn) -> int:
    """Upsert de los canales definidos en el config local. Devuelve nuevos insertados."""
    nuevos = 0
    for ch in config.seed_channel_defs():
        before = db.get_channel_by_ext(conn, ch["ext_id"])
        db.upsert_channel(conn, kind=ch["kind"], ext_id=ch["ext_id"],
                          name=ch["name"], tier=ch["tier"])
        if before is None:
            nuevos += 1
    return nuevos
```

El contenido real de los canales (el recon del handoff §9: JIDs de 7mo B, Séptimo A y B, Jardín Osos, Exploradores, etc.) se escribe a mano en `~/.alfredo/alfredo.local.toml` en el arranque (ver sección "Primer arranque"), nunca en el repo.

- [ ] **Step 2: Crear fixture `tests/fixtures/wacli_chats.json`**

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

- [ ] **Step 3: Escribir el test que falla — `tests/test_discovery.py`**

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
```

- [ ] **Step 4: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_discovery.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.discovery'`

- [ ] **Step 5: Implementar `alfredo/discovery.py`**

```python
"""Descubrimiento de canales nuevos (barrido → tier candidate)."""
from __future__ import annotations

import json

from alfredo import config, db
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner


def discover_whatsapp_channels(conn, *, run: Runner = run_cmd, limit: int = 200) -> list[str]:
    payload = json.loads(run([config.WACLI_BIN, "chats", "list", "--json", "--limit", str(limit)]))
    nuevos: list[str] = []
    for chat in (payload.get("data") or []):  # data puede venir null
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

- [ ] **Step 6: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_discovery.py -v`
Expected: PASS (2 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/seeds.py alfredo/discovery.py tests/fixtures/wacli_chats.json tests/test_discovery.py
git commit -m "feat: seeds de canales (recon) + descubrimiento → tier candidate"
```

---

### Task 7: Collector orquestador (watermark-driven)

**Files:**
- Create: `alfredo/collector.py`
- Test: `tests/test_collector.py`

**Interfaces:**
- Consumes: `db.channels_by_tier`, `db.get_watermark`, `collect_whatsapp`, `collect_gmail`, `Candidate`.
- Produces:
  - `alfredo.collector.collect_new(conn, *, run: Runner = run_cmd, seed_days: int = config.SEED_DAYS, now: datetime | None = None) -> list[Candidate]`
    - Recorre canales tier ∈ {core, watch}.
    - Para cada uno calcula `after` desde el watermark; si no hay watermark usa `now - seed_days`.
    - WhatsApp: `after` = RFC3339 (`...Z`). Email: agrupa por canal pero la query Gmail es global → para email llama `collect_gmail` UNA vez con el `after_date` mínimo entre canales email (formato `YYYY/MM/DD`), y filtra los candidates a dominios de canales email conocidos en tier core/watch.
    - Devuelve la lista combinada de Candidates.
  - `now` inyectable para tests (default `datetime.now(timezone.utc)`).

- [ ] **Step 1: Escribir el test que falla — `tests/test_collector.py`**

```python
from datetime import datetime, timezone

from alfredo import db, collector
from alfredo.seeds import seed_channels


def test_collect_new_uses_seed_window_when_no_watermark(tmp_db, monkeypatch):
    conn = db.connect()
    db.init_db(conn)
    # Un solo canal core de WhatsApp para aislar.
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")

    seen_after = {}

    def fake_wa(ext_id, name, *, after, run, limit=200):
        seen_after[ext_id] = after
        from alfredo.sources.base import Candidate
        return [Candidate.from_text(channel_kind="whatsapp", channel_ext_id=ext_id,
                channel_name=name, source_ref="M1", sender="J",
                ts="2026-06-20T00:00:00Z", text="hola")]

    monkeypatch.setattr(collector, "collect_whatsapp", fake_wa)
    monkeypatch.setattr(collector, "collect_gmail", lambda **k: [])

    now = datetime(2026, 6, 21, tzinfo=timezone.utc)
    cands = collector.collect_new(conn, seed_days=30, now=now)
    assert [c.source_ref for c in cands] == ["M1"]
    # after ≈ now - 30d en RFC3339.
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
    assert called == []  # ni ignored ni candidate se colectan


def test_collect_new_email_uses_watermark_date(tmp_db, monkeypatch):
    # Regresión: el watermark de email es 'YYYY-MM-DD' y debe convertirse a
    # 'YYYY/MM/DD' para la query Gmail `after:`.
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

- [ ] **Step 2: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_collector.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.collector'`

- [ ] **Step 3: Implementar `alfredo/collector.py`**

```python
"""Orquestador de colección: lee solo lo nuevo desde watermarks."""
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
        # Gmail se consulta global; usamos el after más viejo y filtramos por dominio conocido.
        # oldest es 'YYYY-MM-DD' (watermark de email o seed_floor); [:10] es defensivo
        # por si alguna vez llega un timestamp más largo → siempre toma la fecha.
        oldest = min(email_after_dates)
        after_q = oldest[:10].replace("-", "/")  # 'YYYY/MM/DD'
        for c in collect_gmail(after_date=after_q, run=run):
            if c.channel_ext_id in email_domains:
                out.append(c)
    return out
```

- [ ] **Step 4: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_collector.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/collector.py tests/test_collector.py
git commit -m "feat: collector orquestador watermark-driven (WhatsApp + Gmail)"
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
  - `alfredo.classifier.parse_result(result_text: str) -> list[dict]` — strip de fences markdown + `json.loads`.
  - `alfredo.classifier.classify(cands, *, today, dismissed_hints=(), run=run_cmd) -> list[Verdict]`
    - Comando: `["claude","-p",prompt,"--output-format","json","--model",CLASSIFIER_MODEL]`, con `run_cmd(..., strip_anthropic_key=True)`.
    - Parsea el envelope (`{"result": "...", "is_error": ...}`), valida `is_error == False`, parsea `.result` como array, mapea a `Verdict`.
    - Regla: `kind=="dudoso"` → `status="pending_review"`; `accion`/`aviso` → `status="open"`; `ruido` → se descarta (no genera Verdict).

- [ ] **Step 1: Crear `alfredo/classifier_prompt.md`** (la rúbrica — §5 del handoff)

```markdown
Sos Alfredo, un clasificador de mensajes familiares. Decidís qué requiere acción de Ramiro.

Para CADA mensaje devolvé un objeto. Categorías (campo `kind`):
- "accion": requiere algo de Ramiro (pagar, responder, confirmar asistencia, mandar plata/foto/autorización/vianda, completar trámite, presentarse, decidir).
- "aviso": tiene fecha/relevancia pero NO pide acción explícita (acto, feriado, cambio de horario, evento). Igual extraé due_date/due_time/location para el futuro calendario.
- "ruido": charla, stickers, off-topic, info que no le toca.
- "dudoso": no estás seguro. REGLA DE ORO: ante la duda, NO adivines. Marcá "dudoso" y poné `agent_question` con la pregunta concreta. Nunca inventes una acción ni descartes algo dudoso.

Campos por objeto:
{"ref": "<el ref dado>", "kind": "...", "title": "<acción concisa, imperativa>",
 "detail": "<contexto, opcional>", "due_date": "YYYY-MM-DD|null", "due_time": "HH:MM|null",
 "location": "<lugar|null>", "amount": "<monto|null>", "who": "<a quién aplica: hijo/persona|null>",
 "confidence": 0.0, "agent_question": "<solo si dudoso, sino null>"}

Contexto temporal: hoy es {{TODAY}}. Resolvé fechas relativas ("mañana", "el lunes") a fecha absoluta.

Mapa familiar (para saber a quién aplica):
{{FAMILY_MAP}}

{{DISMISSED}}

SALIDA: SOLO un array JSON válido. Sin markdown, sin texto antes ni después.

Mensajes a clasificar:
{{MESSAGES}}
```

- [ ] **Step 2: Crear fixture `tests/fixtures/classifier_result.json`** (envelope real de `claude -p`)

```json
{
  "type": "result",
  "subtype": "success",
  "is_error": false,
  "duration_ms": 9000,
  "num_turns": 1,
  "total_cost_usd": 0.05,
  "result": "[{\"ref\":\"MSG_A\",\"kind\":\"accion\",\"title\":\"Pagar cuota kiosko\",\"detail\":null,\"due_date\":\"2026-06-25\",\"due_time\":null,\"location\":null,\"amount\":null,\"who\":\"Hijo Uno\",\"confidence\":0.95,\"agent_question\":null},{\"ref\":\"MSG_B\",\"kind\":\"ruido\",\"title\":\"charla\",\"confidence\":0.99},{\"ref\":\"MSG_C\",\"kind\":\"dudoso\",\"title\":\"¿Reunión?\",\"confidence\":0.4,\"agent_question\":\"¿Aplica a alguno de los chicos?\"}]"
}
```

- [ ] **Step 3: Escribir el test que falla — `tests/test_classifier.py`**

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
    assert "{{MESSAGES}}" not in prompt  # placeholders resueltos


def test_parse_result_strips_markdown_fences():
    fenced = "```json\n[{\"ref\":\"M1\",\"kind\":\"ruido\",\"confidence\":0.9}]\n```"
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
    # ruido se descarta → no aparece.
    assert set(by_ref) == {"MSG_A", "MSG_C"}
    assert by_ref["MSG_A"].kind == "accion"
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
    # 120 candidatos con CHUNK_SIZE=50 → 3 llamadas a claude -p.
    cands = [_cand(f"M{i}", "x") for i in range(120)]
    calls = []

    def run(args, **kw):
        calls.append(1)
        return '{"is_error": false, "result": "[]"}'

    classifier.classify(cands, today="2026-06-21", run=run)
    assert len(calls) == 3
```

- [ ] **Step 4: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_classifier.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.classifier'`

- [ ] **Step 5: Implementar `alfredo/classifier.py`**

```python
"""El cerebro: clasifica candidatos vía claude -p headless."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner

_PROMPT = Path(__file__).parent / "classifier_prompt.md"

# kind → status del item resultante. 'ruido' se descarta.
_STATUS = {"accion": "open", "aviso": "open", "dudoso": "pending_review"}

CHUNK_SIZE = 50          # candidatos por llamada a claude -p (evita prompts gigantes / timeout)
_CLASSIFY_TIMEOUT = 600  # segundos por chunk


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
        f"[{c.source_ref}] (canal: {c.channel_name}; de: {c.sender}) {c.text}"
        for c in cands
    ]
    dismissed = ""
    if dismissed_hints:
        dismissed = ("Patrones que el usuario ya descartó antes (tratá similares como ruido):\n"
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
    """Clasifica en chunks de CHUNK_SIZE para no mandar un prompt gigante a claude -p
    (un seed de 30 días puede traer cientos de mensajes → timeout en una sola llamada)."""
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
        raise ClassifierError(f"claude -p falló: {envelope.get('result')!r}")
    rows = parse_result(envelope["result"])

    verdicts: list[Verdict] = []
    for r in rows:
        kind = r.get("kind", "dudoso")
        status = _STATUS.get(kind)
        if status is None:  # 'ruido' → descartar
            continue
        verdicts.append(Verdict(
            source_ref=r["ref"],
            kind=kind,
            status=status,
            title=r.get("title") or "(sin título)",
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

Nota: `run_cmd` acepta `strip_anthropic_key` como kwarg; el fake runner de los tests debe aceptar `**kw` (ver test).

- [ ] **Step 6: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_classifier.py -v`
Expected: PASS (4 passed)

- [ ] **Step 7: Commit**

```bash
git add alfredo/classifier_prompt.md alfredo/classifier.py tests/fixtures/classifier_result.json tests/test_classifier.py
git commit -m "feat: classifier headless (claude -p) con rúbrica accion/aviso/ruido/dudoso"
```

---

### Task 9: Store (aplicar veredictos, dedup, watermarks, decisions)

**Files:**
- Create: `alfredo/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `db.connect`, `db.get_channel_by_ext`, `db.set_watermark`, `Candidate`, `classifier.Verdict`.
- Produces:
  - `alfredo.store.apply_verdicts(conn, cands: list[Candidate], verdicts: list[Verdict]) -> dict` — devuelve `{"inserted": int, "skipped": int}`. Mapea verdicts por `source_ref` al Candidate; upsert idempotente por `(channel_id, source_ref)` (ON CONFLICT → skip, no pisa estado editado por el usuario); inserta `amount/who/etc.`.
  - `alfredo.store.advance_watermarks(conn, cands: list[Candidate]) -> None` — por canal, fija watermark al `ts` máximo visto y su `source_ref`.
  - `alfredo.store.recent_dismissed_titles(conn, limit: int = 20) -> list[str]` — títulos de items `dismissed` (para alimentar al classifier).
  - `alfredo.store.mark_item(conn, item_id: int, status: str) -> None` — `done`/`dismissed`; setea `done_at` y registra una fila en `decisions`.

- [ ] **Step 1: Escribir el test que falla — `tests/test_store.py`**

```python
from alfredo import db, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="X", tier="core")
    return conn


def _cand(ref, ts, text="hola"):
    return Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
        channel_name="X", source_ref=ref, sender="J", ts=ts, text=text)


def test_apply_verdicts_inserts_items(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z", "pagar cuota")]
    verdicts = [Verdict(source_ref="M1", kind="accion", status="open",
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
    v = [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)]
    store.apply_verdicts(conn, cands, v)
    res2 = store.apply_verdicts(conn, cands, v)  # idempotente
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
        [Verdict(source_ref="M1", kind="accion", status="open", title="Rifa", confidence=0.9)])
    item_id = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_item(conn, item_id, "dismissed")
    row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    assert row["status"] == "dismissed"
    dec = conn.execute("SELECT * FROM decisions WHERE item_id=?", (item_id,)).fetchone()
    assert dec["kind"] == "dismiss"
    assert "Rifa" in store.recent_dismissed_titles(conn)
```

- [ ] **Step 2: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_store.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.store'`

- [ ] **Step 3: Implementar `alfredo/store.py`**

```python
"""Escritura del source of truth: items, watermarks, decisions."""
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

- [ ] **Step 4: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_store.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat: store idempotente (items dedup + watermarks + decisions)"
```

---

### Task 10: Notifier (1 nota a WhatsApp)

**Files:**
- Create: `alfredo/notifier.py`
- Test: `tests/test_notifier.py`

**Interfaces:**
- Consumes: `db`, `config.OWN_JID`, `config.WACLI_BIN`, `Runner`.
- Produces:
  - `alfredo.notifier.build_digest(conn, *, today: str) -> str | None` — `None` si no hay nada nuevo que avisar. Si hay, arma 1 línea tipo `📋 3 para revisar · 1 vence mañana (Pagar cuota Club)`. Cuenta: items `pending_review` + items `open` con `due_date` dentro de 2 días.
  - `alfredo.notifier.notify(conn, *, today: str, run: Runner = run_cmd) -> bool` — si `build_digest` no es None, manda `["wacli","send","text","--to",config.own_jid(),"--message",digest]` y devuelve True; sino False.

- [ ] **Step 1: Escribir el test que falla — `tests/test_notifier.py`**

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
        Verdict(source_ref="M1", kind="dudoso", status="pending_review",
                title="¿Reunión?", confidence=0.4, agent_question="¿quién?"),
        Verdict(source_ref="M2", kind="accion", status="open",
                title="Pagar cuota Club", due_date="2026-06-22", confidence=0.9),
    ])
    digest = notifier.build_digest(conn, today="2026-06-21")
    assert "1 para revisar" in digest
    assert "vence" in digest
    assert "Club" in digest


def test_notify_sends_to_own_jid(tmp_db, local_config):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="dudoso", status="pending_review",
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

- [ ] **Step 2: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_notifier.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.notifier'`

- [ ] **Step 3: Implementar `alfredo/notifier.py`**

```python
"""Notifier: 1 nota a la nota personal de WhatsApp por corrida."""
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

- [ ] **Step 4: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_notifier.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add alfredo/notifier.py tests/test_notifier.py
git commit -m "feat: notifier (1 nota WhatsApp con digest de pendientes)"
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
  - `alfredo.cli.run_pipeline(conn, *, run: Runner = run_cmd, now=None, notify=True) -> dict` — orquesta: discover → collect_new → classify (con `dismissed_hints` de store) → apply_verdicts → advance_watermarks → notify. Devuelve `{"candidates": n, "items": n, "notified": bool}`.
  - `alfredo.cli.main(argv=None) -> int` — argparse con subcomandos:
    - `run` → `run_pipeline`.
    - `seed` → `seed_channels` + setea pipeline con ventana SEED_DAYS (idéntico a `run`; la ventana ya es default sin watermark).
    - `channels [--tier T]` → lista canales.
    - `channels set <ext_id> <tier>` → cambia tier (registra decision promote/ignore).
    - `items [--status S]` → lista items.
    - `item <id> done|dismiss` → `store.mark_item`.
  - `alfredo/__main__.py` llama `sys.exit(cli.main())`.

- [ ] **Step 1: Escribir el test que falla — `tests/test_cli.py`**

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
    # MSG_A (único válido del fixture) → clasificado accion → 1 item.
    assert res["items"] >= 1
    row = conn.execute("SELECT count(*) FROM items").fetchone()[0]
    assert row >= 1


def test_main_seed_then_channels_filters_by_tier(tmp_db, local_config, capsys):
    assert cli.main(["seed", "--no-run"]) == 0
    cli.main(["channels", "--tier", "core"])
    out = capsys.readouterr().out
    # El filtro --tier core debe mostrar canales core y NO los candidate.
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
        "VALUES (1,'accion','open','T','M1')")
    conn.commit()
    assert cli.main(["item", "1", "dismiss"]) == 0
    assert db.connect().execute(
        "SELECT status FROM items WHERE id=1").fetchone()[0] == "dismissed"
```

- [ ] **Step 2: Correr el test y verificar que falla**

Run: `python -m pytest tests/test_cli.py -v`
Expected: FAIL con `ModuleNotFoundError: No module named 'alfredo.cli'`

- [ ] **Step 3: Implementar `alfredo/cli.py`**

```python
"""CLI de Alfredo: run | seed | channels | items | item."""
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
    pc.add_argument("set_tier", nargs="?", default=None)   # tier para `channels set <ext> <tier>`
    pc.add_argument("--tier", dest="tier", default=None)   # filtro para listar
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

Nota sobre el parser `channels`: el tier para `channels set <ext_id> <tier>` usa el posicional `set_tier`, y el filtro de listado usa el flag `--tier` (dest `tier`). Son **dest distintos a propósito** — si compartieran dest, argparse pisaría el valor del flag con el default del posicional y `channels --tier core` resolvería a `None` (filtro roto, verificado). `set` lee `args.set_tier`; listar lee `args.tier`.

- [ ] **Step 4: Crear `alfredo/__main__.py`**

```python
import sys

from alfredo.cli import main

if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Correr los tests y verificar que pasan**

Run: `python -m pytest tests/test_cli.py -v`
Expected: PASS (3 passed)

- [ ] **Step 6: Correr toda la suite**

Run: `python -m pytest -v`
Expected: PASS (todos los tests de tasks 1–11)

- [ ] **Step 7: Commit**

```bash
git add alfredo/cli.py alfredo/__main__.py tests/test_cli.py
git commit -m "feat: CLI (run/seed/channels/items/item) cableando el pipeline"
```

---

### Task 12: Wrapper de cron y enganche al LaunchAgent

**Files:**
- Create: `scripts/alfredo-cron.sh`
- Modify: `~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist` (cambia ProgramArguments para llamar al wrapper)

**Interfaces:**
- Consumes: `python -m alfredo run`, `wacli sync --once`.
- Produces: `scripts/alfredo-cron.sh` que corre el sync y, al terminar, Alfredo.

**Nota:** esta tarea toca infra que ya funciona. Hacer backup del plist antes y verificar manualmente.

- [ ] **Step 1: Crear `scripts/alfredo-cron.sh`**

```bash
#!/usr/bin/env bash
# Cadencia de Alfredo: sync de WhatsApp y, al terminar, corrida del pipeline.
# Lo invoca el LaunchAgent com.ramiroaraujo.wacli-sync a las 13:00 y 21:00.
set -uo pipefail

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
LOG="$HOME/.wacli/sync-cron.log"

echo "[alfredo-cron $(date -u +%FT%TZ)] sync start" >>"$LOG"
/opt/homebrew/bin/wacli sync --once --idle-exit 20s --max-reconnect 3m >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] sync done, running alfredo" >>"$LOG"

cd "$ALFREDO_DIR" || exit 1
# ANTHROPIC_API_KEY se remueve dentro del classifier; igual lo dejamos limpio acá.
/opt/homebrew/bin/python3 -m alfredo run >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] alfredo done (exit $?)" >>"$LOG"
```

- [ ] **Step 2: Hacerlo ejecutable**

Run: `chmod +x /Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh`
Expected: sin salida (éxito)

- [ ] **Step 3: Smoke test manual del wrapper (sin cron)**

Run: `bash /Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh && tail -20 ~/.wacli/sync-cron.log`
Expected: el log muestra `sync start`, `sync done`, `alfredo done (exit 0)`.

- [ ] **Step 4: Backup del plist existente**

Run: `cp ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist.bak`
Expected: sin salida (éxito)

- [ ] **Step 5: Reemplazar `ProgramArguments` del plist para llamar al wrapper**

Editar `~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist`: reemplazar el bloque `ProgramArguments` actual (los 8 `<string>` de `wacli sync …`) por:

```xml
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/ramiroaraujo/Development/alfredo/scripts/alfredo-cron.sh</string>
    </array>
```

Dejar intactos `StartCalendarInterval`, `RunAtLoad`, `StandardOutPath`, `StandardErrorPath`.

- [ ] **Step 6: Recargar el LaunchAgent**

Run:
```bash
launchctl unload ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist
launchctl load ~/Library/LaunchAgents/com.ramiroaraujo.wacli-sync.plist
launchctl list | grep wacli-sync
```
Expected: aparece `com.ramiroaraujo.wacli-sync` en la lista (cargado).

- [ ] **Step 7: Disparo manual del LaunchAgent para validar end-to-end**

Run: `launchctl start com.ramiroaraujo.wacli-sync && sleep 5 && tail -30 ~/.wacli/sync-cron.log`
Expected: el log muestra una corrida completa (sync + alfredo). Verificar items con `cd /Users/ramiroaraujo/Development/alfredo && python3 -m alfredo items`.

- [ ] **Step 8: Commit**

```bash
git add scripts/alfredo-cron.sh
git commit -m "feat: wrapper de cron (sync → alfredo) enganchado al LaunchAgent"
```

---

## Primer arranque (post-implementación)

**Paso 0 — crear el config local con los datos privados** (fuera del repo, nunca trackeado).
Escribir `~/.alfredo/alfredo.local.toml` con el JID propio, el mapa familiar y los canales del recon.
**Los valores reales (JIDs, nombres, dominios) salen de HANDOFF.md §9 y del mapa familiar §9** — no se reproducen acá para no duplicar PII en un archivo trackeado. Estructura:

```toml
own_jid = "<tu-numero>@s.whatsapp.net"

family_map = """
<mapa familiar de HANDOFF.md §9: qué hijo va a qué grado/escuela>
"""

# Un bloque [[channels]] por canal (core/watch/candidate), JIDs de HANDOFF.md §9:
[[channels]]
kind = "whatsapp"        # o "email"
ext_id = "<jid o dominio>"
name = "<nombre legible>"
tier = "core"            # core | watch | candidate | ignored
# … repetir para cada canal del recon …
```

> El archivo real ya fue creado en `~/.alfredo/alfredo.local.toml` con los 10 canales del recon durante la sesión de implementación. Verificar/ajustar antes del primer run.

**Paso 1 — seed + corrida inicial** (barrido del último mes):

```bash
cd /Users/ramiroaraujo/Development/alfredo
.venv/bin/python -m alfredo seed                 # siembra canales del toml + corre ventana de 30 días
.venv/bin/python -m alfredo items                # revisar lo destilado
.venv/bin/python -m alfredo channels --tier candidate   # triage de canales nuevos
.venv/bin/python -m alfredo channels set <jid> core     # promover los que importan
```

A partir de ahí, las corridas incrementales (2x/día) las dispara el LaunchAgent.

---

## Self-Review (checklist del autor)

**Spec coverage (HANDOFF.md):**
- §3 pipeline `collector → classifier → store → notifier` → Tasks 4–11. ✓
- §4 modelo de datos (channels/items/watermarks/decisions) → Task 2 schema. ✓
- §5 rúbrica classifier (accion/aviso/ruido/dudoso, regla de oro) → Task 8 prompt + mapping. ✓
- §6 triage y ciclo de vida (pending_review→open→done; dismissed; candidate channels) → Tasks 6 (discovery), 9 (mark_item/decisions), 11 (CLI channels/item). ✓
- §7 notificación (1 nota WhatsApp) → Task 10. ✓
- §8 Fase 1 + seed último mes → Task 11 (seed) + sección "Primer arranque". ✓
- §9 inventario de canales (core + candidatos) → Task 6 seeds. ✓
- §10 tooling verificado (wacli/gws/claude) → de-riskeado en sesión; comandos exactos en Tasks 4/5/8/10. ✓
- Watermark / "solo lo nuevo" / dedup por (channel_id, source_ref) → Tasks 7 + 9. ✓
- Aprendizaje (consultar decisions) → versión MVP: `recent_dismissed_titles` alimenta al classifier (Task 8/9/11). Pattern-matching completo queda como mejora futura (documentado).

**Deferred a Fase 2 (consistente con el handoff §8):** listener `wacli sync --follow --webhook`, chat de comandos, UI de revisión, calendario desde `aviso`, identificación fina de remitentes de las otras escuelas (Escuela del Sol, Jardín de los Cerezos) y confirmación de JIDs faltantes (Hermanos, Cuerpo A) — se resuelven por triage en runtime.

**Type consistency:** `Candidate` (campos), `Verdict` (campos + status mapping), `Runner` y firmas de `collect_whatsapp(ext_id,name,*,after,run,limit)` / `collect_gmail(*,after_date,run,max_results)` / `classify(...,run)` / `apply_verdicts(conn,cands,verdicts)` consistentes entre tasks. Fakes de test aceptan `**kw` donde el real recibe `strip_anthropic_key`. ✓

**Placeholders:** sin TODO/TBD; todo el código y los comandos están completos. Los `{{...}}` del prompt son marcadores que `build_prompt` resuelve (testeado). ✓

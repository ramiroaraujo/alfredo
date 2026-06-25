# Referencias rastreables en reminders (Fase 4) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Que cada reminder permita rastrear el origen — WhatsApp suma fecha+hora local del mensaje; email suma un link directo a Gmail (búsqueda por Message-ID) en las notas.

**Architecture:** Nueva columna `source_ts` en items (persistida al insertar, backfilleable vía wacli). `build_notes` arma el sufijo por tipo de canal: WhatsApp → `vía <grupo> · dd/mm HH:MM` (hora BA vía `zoneinfo`), email → `vía <canal>` + URL `rfc822msgid:`. Comando one-time `alfredo backfill-refs` reusa el camino de re-sync (delete+recreate) de Fase 3 para enriquecer los reminders actuales.

**Tech Stack:** Python 3.14 stdlib-only en runtime (sqlite3, json, datetime, zoneinfo, urllib.parse), pytest dev-only, `.venv` en la raíz. CLIs externos (`wacli`, `reminders`) detrás del `Runner` inyectable.

## Global Constraints

- Stdlib-only en runtime; pytest solo en dev. Correr con `.venv/bin/python -m pytest`.
- NO PII familiar en archivos versionados (teléfonos, nombres de hijos, JIDs/dominios reales). Tests 100% sintéticos (`x@g.us`, `colegio.example`, `Grupo X`). El índice de cuenta de Gmail NO se hardcodea: sale del toml local (`gmail_account_index`, default `"0"`).
- `wacli` SIEMPRE detrás del `run` inyectable (testeable con fakes). No llamar binarios directo en código testeado.
- Conservador/graceful: si falta `source_ts` o el `source_ref` no parece Message-ID, se omite el dato extra (nunca rompe la nota).
- `source_ts` es columna TEXT nueva → migración idempotente vía `db._migrate` (igual que `reminder_id`/`urgency`), NO reescribir el schema.
- Subagentes: stagear archivos explícitos en cada commit (NUNCA `git add -A`).
- Timezone WhatsApp: `America/Argentina/Buenos_Aires` vía `zoneinfo` (stdlib; macOS trae la base de tz del sistema).

---

## File Structure

- **Modify** `alfredo/schema.sql` — agregar columna `source_ts TEXT` al CREATE de items.
- **Modify** `alfredo/db.py` — agregar `source_ts` a `_ITEM_COLUMNS` (migración).
- **Modify** `alfredo/config.py` — `gmail_account_index()`.
- **Modify** `alfredo/store.py` — `apply_verdicts` persiste `source_ts`; nuevos `set_source_ts`, `mark_for_resync`.
- **Modify** `alfredo/reminders_sync.py` — `build_notes` enriquecido + helpers `_local_hhmm`/`_gmail_url`; push query suma `source_ref`/`source_ts`/`kind`.
- **Modify** `alfredo/sources/whatsapp.py` — `fetch_message_ts` (wacli messages show).
- **Create** `alfredo/backfill.py` — `backfill_refs` (orquestación one-time).
- **Modify** `alfredo/cli.py` — comando `backfill-refs`.
- **Modify/Create tests**: `tests/test_db.py`, `tests/test_config.py`, `tests/test_store.py`, `tests/test_reminders_sync.py`, `tests/test_whatsapp_source.py`, `tests/test_backfill.py`, `tests/test_cli.py`.

---

## Task 1: Fundación — schema `source_ts` + migración + `config.gmail_account_index`

**Files:**
- Modify: `alfredo/schema.sql:30`
- Modify: `alfredo/db.py:11-15`
- Modify: `alfredo/config.py`
- Test: `tests/test_db.py`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - Columna `items.source_ts TEXT` (fresca vía schema; vieja vía `_migrate`).
  - `config.gmail_account_index() -> str` — índice de cuenta Gmail del toml local (default `"0"`).

- [ ] **Step 1: Write the failing tests**

En `tests/test_db.py`, agregar:

```python
def test_migrate_adds_source_ts_to_old_db(tmp_db):
    conn = db.connect()
    # tabla items "vieja" sin las columnas nuevas
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
                 "kind TEXT, status TEXT, title TEXT, source_ref TEXT)")
    db._migrate(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "source_ts" in cols
```

En `tests/test_config.py`, agregar:

```python
def test_gmail_account_index_default(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {})
    assert config.gmail_account_index() == "0"


def test_gmail_account_index_override(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "load_local", lambda: {"gmail_account_index": 2})
    assert config.gmail_account_index() == "2"
```

(`tests/test_db.py` ya importa `db`; `tests/test_config.py` ya importa lo necesario — si no, agregá `from alfredo import config` arriba.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_db.py::test_migrate_adds_source_ts_to_old_db tests/test_config.py::test_gmail_account_index_default tests/test_config.py::test_gmail_account_index_override -v`
Expected: FAIL (source_ts no se agrega; `gmail_account_index` no existe → AttributeError).

- [ ] **Step 3: Add `source_ts` to schema**

En `alfredo/schema.sql`, después de la línea `urgency TEXT,` (línea 30), agregar:

```sql
  source_ts      TEXT,
```

- [ ] **Step 4: Add `source_ts` to the migration**

En `alfredo/db.py`, extender `_ITEM_COLUMNS`:

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
    ("source_ts", "TEXT"),
)
```

- [ ] **Step 5: Add `config.gmail_account_index`**

En `alfredo/config.py`, agregar al final:

```python
def gmail_account_index() -> str:
    """Índice de cuenta de Gmail para las URLs de los reminders (.../mail/u/<n>/)."""
    return str(load_local().get("gmail_account_index", "0"))
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_db.py tests/test_config.py -v`
Expected: PASS (nuevos + existentes).

- [ ] **Step 7: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py alfredo/config.py tests/test_db.py tests/test_config.py
git commit -m "feat: columna source_ts (migración) + config.gmail_account_index"
```

---

## Task 2: store — persistir `source_ts` + `set_source_ts` + `mark_for_resync`

**Files:**
- Modify: `alfredo/store.py:21-31` (INSERT de `apply_verdicts`)
- Modify: `alfredo/store.py` (helpers nuevos al final)
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: columna `items.source_ts` (Task 1); `Candidate.ts`.
- Produces:
  - `apply_verdicts` ahora persiste `source_ts = cand.ts`.
  - `store.set_source_ts(conn, item_id: int, source_ts: str) -> None`.
  - `store.mark_for_resync(conn, item_id: int) -> None` — `reminder_synced_at=NULL` manteniendo `reminder_id` (dispara delete+recreate de Fase 3).

- [ ] **Step 1: Write the failing tests**

En `tests/test_store.py`, agregar (reusa `_setup`/`_cand`):

```python
def test_apply_verdicts_persists_source_ts(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    store.apply_verdicts(conn, cands,
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    row = conn.execute("SELECT source_ts FROM items WHERE source_ref='M1'").fetchone()
    assert row["source_ts"] == "2026-06-20T10:00:00Z"


def test_set_source_ts(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_source_ts(conn, iid, "2026-06-01T01:03:41Z")
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] == "2026-06-01T01:03:41Z"


def test_mark_for_resync_keeps_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    store.set_reminder_id(conn, iid, "E1")
    store.mark_for_resync(conn, iid)
    row = conn.execute("SELECT reminder_synced_at, reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_synced_at"] is None
    assert row["reminder_id"] == "E1"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_store.py::test_apply_verdicts_persists_source_ts tests/test_store.py::test_set_source_ts tests/test_store.py::test_mark_for_resync_keeps_reminder_id -v`
Expected: FAIL (source_ts no se persiste; helpers inexistentes).

- [ ] **Step 3: Persist `source_ts` in `apply_verdicts`**

En `alfredo/store.py`, reemplazar el INSERT de `apply_verdicts` (líneas 21-31) por (agrega `source_ts` como 16ª columna):

```python
        cur = conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time,
                location, amount, who, confidence, agent_question,
                source_ref, source_excerpt, urgency, source_ts)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO NOTHING""",
            (channel["id"], v.kind, v.status, v.title, v.detail, v.due_date,
             v.due_time, v.location, v.amount, v.who, v.confidence,
             v.agent_question, cand.source_ref, cand.excerpt, v.urgency, cand.ts),
        )
```

- [ ] **Step 4: Add the helpers**

En `alfredo/store.py`, agregar al final:

```python
def set_source_ts(conn, item_id: int, source_ts: str) -> None:
    conn.execute("UPDATE items SET source_ts=? WHERE id=?", (source_ts, item_id))
    conn.commit()


def mark_for_resync(conn, item_id: int) -> None:
    """Fuerza re-sync del reminder (synced_at=NULL) manteniendo reminder_id (delete+recreate)."""
    conn.execute(
        "UPDATE items SET reminder_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    conn.commit()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: PASS (nuevos + existentes; los existentes de `apply_verdicts` siguen verdes porque source_ts es columna extra opcional).

- [ ] **Step 6: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat(store): persistir source_ts en apply_verdicts + set_source_ts/mark_for_resync"
```

---

## Task 3: reminders_sync — `build_notes` enriquecido (hora WhatsApp + link Gmail)

**Files:**
- Modify: `alfredo/reminders_sync.py` (imports, helpers, `build_notes`, push query)
- Test: `tests/test_reminders_sync.py`

**Interfaces:**
- Consumes: `config.gmail_account_index` (Task 1); columnas `source_ts`/`source_ref`/`channels.kind`.
- Produces:
  - `build_notes(detail, channel_name, item_id, *, kind, source_ts=None, source_ref=None) -> str` (firma nueva).
  - Helpers `_local_hhmm(source_ts) -> str | None`, `_gmail_url(source_ref) -> str | None`.

- [ ] **Step 1: Write the failing tests**

En `tests/test_reminders_sync.py`, agregar (importá el módulo arriba: `from alfredo import reminders_sync` ya está):

```python
def test_build_notes_whatsapp_with_ts():
    notes = reminders_sync.build_notes("d", "Grupo X", 5, kind="whatsapp",
                                       source_ts="2026-06-01T01:03:41Z")
    assert "vía Grupo X · 31/05 22:03" in notes   # UTC 01:03 → Buenos Aires (-3) = 31/05 22:03
    assert "[alfredo:5]" in notes


def test_build_notes_whatsapp_without_ts():
    notes = reminders_sync.build_notes("d", "Grupo X", 5, kind="whatsapp", source_ts=None)
    assert "vía Grupo X" in notes
    assert "·" not in notes


def test_build_notes_email_with_msgid(monkeypatch):
    from alfredo import config
    monkeypatch.setattr(config, "gmail_account_index", lambda: "0")
    notes = reminders_sync.build_notes("d", "Colegio", 9, kind="email",
                                       source_ref="abc$def@colegio.example")
    assert "https://mail.google.com/mail/u/0/#search/rfc822msgid:" in notes
    assert "abc%24def%40colegio.example" in notes   # URL-encodeado ($→%24, @→%40)
    assert "[alfredo:9]" in notes


def test_build_notes_email_without_msgid():
    notes = reminders_sync.build_notes("d", "Colegio", 9, kind="email",
                                       source_ref="deadbeef1234")   # sin @ → id interno, no Message-ID
    assert "mail.google.com" not in notes
    assert "vía Colegio" in notes


def test_local_hhmm_invalid_returns_none():
    assert reminders_sync._local_hhmm("") is None
    assert reminders_sync._local_hhmm("no-es-fecha") is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -k "build_notes or local_hhmm" -v`
Expected: FAIL (firma vieja de `build_notes` no acepta `kind=`; helpers inexistentes).

- [ ] **Step 3: Add imports + helpers**

En `alfredo/reminders_sync.py`, reemplazar el bloque de imports (líneas 1-10) por:

```python
"""Orquestador de sincronización con Mac Reminders (two-way)."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from alfredo import config, reminders, store
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_MARKER = re.compile(r"\[alfredo:(\d+)\]")
_BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _local_hhmm(source_ts) -> str | None:
    """RFC3339 UTC → 'dd/mm HH:MM' en hora de Buenos Aires. None si falta/no parsea."""
    if not source_ts:
        return None
    try:
        dt = datetime.fromisoformat(source_ts)
    except (TypeError, ValueError):
        return None
    return dt.astimezone(_BA_TZ).strftime("%d/%m %H:%M")


def _gmail_url(source_ref) -> str | None:
    """Link de Gmail al mensaje exacto (búsqueda por Message-ID). None si no parece Message-ID."""
    if not source_ref or "@" not in source_ref:
        return None
    n = config.gmail_account_index()
    return f"https://mail.google.com/mail/u/{n}/#search/rfc822msgid:{quote(source_ref, safe='')}"
```

- [ ] **Step 4: Rewrite `build_notes`**

En `alfredo/reminders_sync.py`, reemplazar la función `build_notes` (era líneas 13-19) por:

```python
def build_notes(detail, channel_name: str, item_id: int, *,
                kind: str, source_ts=None, source_ref=None) -> str:
    parts = []
    if detail:
        parts.append(detail)
    if kind == "whatsapp":
        hhmm = _local_hhmm(source_ts)
        parts.append(f"vía {channel_name} · {hhmm}" if hhmm else f"vía {channel_name}")
    else:
        parts.append(f"vía {channel_name}")
        if kind == "email":
            url = _gmail_url(source_ref)
            if url:
                parts.append(url)
    parts.append(f"[alfredo:{item_id}]")
    return "\n".join(parts)
```

- [ ] **Step 5: Run the new build_notes tests (green)**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -k "build_notes or local_hhmm" -v`
Expected: PASS.

- [ ] **Step 6: Wire `build_notes` into the push query**

En `alfredo/reminders_sync.py`, reemplazar el bloque del push loop (era líneas 63-81) por (suma `source_ref`/`source_ts`/`kind` al SELECT y al call):

```python
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       i.reminder_id, i.source_ref, i.source_ts, "
        "       c.name AS channel, c.kind AS ckind "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='accion' AND i.reminder_synced_at IS NULL"
    ).fetchall():
        if row["reminder_id"]:
            reminders.delete_reminder(row["reminder_id"], run=run)
            store.set_reminder_id(conn, row["id"], None)
        reminders.add_reminder(
            title=row["title"],
            notes=build_notes(row["detail"], row["channel"], row["id"],
                              kind=row["ckind"], source_ts=row["source_ts"],
                              source_ref=row["source_ref"]),
            due_date=row["due_date"],
            due_time=row["due_time"],
            priority=row["urgency"] or "none",
            run=run,
        )
        store.mark_reminder_pushed(conn, row["id"])
        pushed += 1
```

- [ ] **Step 7: Run the full reminders_sync suite (no regression)**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: PASS (todos: los nuevos + los existentes de Fase 2/3 — estos no aseveran el contenido exacto de la línea `vía`, así que el dato extra no los rompe).

- [ ] **Step 8: Commit**

```bash
git add alfredo/reminders_sync.py tests/test_reminders_sync.py
git commit -m "feat(reminders_sync): notas con hora WhatsApp (BA) y link Gmail por Message-ID"
```

---

## Task 4: backfill — `wacli messages show` + `backfill_refs` + comando `alfredo backfill-refs`

**Files:**
- Modify: `alfredo/sources/whatsapp.py` (helper `fetch_message_ts`)
- Create: `alfredo/backfill.py`
- Modify: `alfredo/cli.py` (import + `_cmd_backfill_refs` + subparser)
- Test: `tests/test_whatsapp_source.py`, `tests/test_backfill.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `store.set_source_ts`/`mark_for_resync` (Task 2); `reminders_sync.sync`; `config.WACLI_BIN`; `Runner`.
- Produces:
  - `whatsapp.fetch_message_ts(chat: str, msg_id: str, *, run) -> str | None`.
  - `backfill.backfill_refs(conn, *, run) -> dict` (`{"source_ts_filled", "resynced"}`).
  - CLI `alfredo backfill-refs`.

- [ ] **Step 1: Write the failing tests**

En `tests/test_whatsapp_source.py`, agregar (el archivo ya importa `json`; si no, agregalo):

```python
def test_fetch_message_ts_returns_timestamp():
    from alfredo.sources import whatsapp
    def run(args, **kw):
        assert "messages" in args and "show" in args and "--id" in args
        return json.dumps({"success": True, "data": {"Timestamp": "2026-06-01T01:03:41Z"}})
    assert whatsapp.fetch_message_ts("x@g.us", "MID1", run=run) == "2026-06-01T01:03:41Z"


def test_fetch_message_ts_none_on_failure():
    from alfredo.sources import whatsapp
    def run(args, **kw):
        return json.dumps({"success": False, "data": None, "error": "not found"})
    assert whatsapp.fetch_message_ts("x@g.us", "MID1", run=run) is None
```

Crear `tests/test_backfill.py`:

```python
import json

from alfredo import backfill, db, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="Grupo X", tier="core")
    return conn


def _pushed_item_without_ts(conn):
    store.apply_verdicts(conn,
        [Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
            channel_name="Grupo X", source_ref="MID1", sender="J",
            ts="2026-06-01T01:03:41Z", text="t")],
        [Verdict(source_ref="MID1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='MID1'").fetchone()[0]
    # simular item viejo: ya pusheado con reminder vivo pero SIN source_ts
    conn.execute("UPDATE items SET source_ts=NULL, reminder_synced_at=datetime('now'), "
                 "reminder_id='E1' WHERE id=?", (iid,))
    conn.commit()
    return iid


def test_backfill_refs_fills_ts_and_resyncs(tmp_db):
    conn = _setup(tmp_db)
    iid = _pushed_item_without_ts(conn)
    calls = []
    def run(args, **kw):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\n"
        if "messages" in args and "show" in args:
            return json.dumps({"success": True, "data": {"Timestamp": "2026-06-01T01:03:41Z"}})
        if "show" in args and "--format" in args:   # reminders show
            return json.dumps([{"externalId": "E1", "isCompleted": False,
                                "notes": f"[alfredo:{iid}]", "title": "T"}])
        return ""
    res = backfill.backfill_refs(conn, run=run)
    assert res["source_ts_filled"] == 1
    assert res["resynced"] >= 1
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] == "2026-06-01T01:03:41Z"
    assert any("messages" in c and "show" in c for c in calls)      # consultó wacli
    assert any("delete" in c and "E1" in c for c in calls)          # borró el reminder viejo
    assert any("add" in c for c in calls)                           # recreó


def test_backfill_refs_isolates_wacli_failure(tmp_db):
    conn = _setup(tmp_db)
    iid = _pushed_item_without_ts(conn)
    def run(args, **kw):
        if "show-lists" in args:
            return "Alfredo\n"
        if "messages" in args and "show" in args:
            return json.dumps({"success": False, "data": None, "error": "not found"})
        if "show" in args and "--format" in args:
            return json.dumps([{"externalId": "E1", "isCompleted": False,
                                "notes": f"[alfredo:{iid}]", "title": "T"}])
        return ""
    res = backfill.backfill_refs(conn, run=run)
    assert res["source_ts_filled"] == 0                              # wacli no dio ts
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] is None
    assert res["resynced"] >= 1                                      # igual re-sincroniza, no crashea
```

En `tests/test_cli.py`, agregar:

```python
def test_main_backfill_refs_runs(tmp_db, monkeypatch, capsys):
    conn = db.connect()
    db.init_db(conn)
    monkeypatch.setattr(cli.backfill, "backfill_refs",
                        lambda c, **k: {"source_ts_filled": 2, "resynced": 3})
    assert cli.main(["backfill-refs"]) == 0
    out = capsys.readouterr().out
    assert "source_ts_backfilleados=2" in out and "re-sincronizados=3" in out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_whatsapp_source.py -k fetch_message_ts tests/test_backfill.py tests/test_cli.py::test_main_backfill_refs_runs -v`
Expected: FAIL (`fetch_message_ts` / módulo `backfill` / `cli.backfill` inexistentes).

- [ ] **Step 3: Add `fetch_message_ts` to the WhatsApp source**

En `alfredo/sources/whatsapp.py`, agregar al final (el módulo ya tiene `import json`, `config`, `run_cmd`, `Runner`):

```python
def fetch_message_ts(chat: str, msg_id: str, *, run: Runner = run_cmd) -> str | None:
    """Trae el Timestamp (RFC3339) de un mensaje por chat+MsgID vía wacli. None si no está."""
    args = [config.WACLI_BIN, "messages", "show",
            "--chat", chat, "--id", msg_id, "--json"]
    payload = json.loads(run(args))
    if not payload.get("success"):
        return None
    return (payload.get("data") or {}).get("Timestamp") or None
```

- [ ] **Step 4: Create `alfredo/backfill.py`**

```python
"""Backfill one-time de referencias rastreables (hora WhatsApp / link email) en reminders."""
from __future__ import annotations

from alfredo import reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import whatsapp
from alfredo.sources.base import Runner


def backfill_refs(conn, *, run: Runner = run_cmd) -> dict:
    # Pass 1: reconcilia para rellenar reminder_id de los reminders ya pusheados
    # (sin esto, forzar re-sync de un item con reminder_id NULL crearía un duplicado).
    reminders_sync.sync(conn, run=run)

    # WhatsApp: recuperar el source_ts faltante de items abiertos vía wacli.
    filled = 0
    rows = conn.execute(
        "SELECT i.id, i.source_ref, c.ext_id FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE c.kind='whatsapp' AND i.status='open' AND i.kind='accion' AND i.source_ts IS NULL"
    ).fetchall()
    for row in rows:
        try:
            ts = whatsapp.fetch_message_ts(row["ext_id"], row["source_ref"], run=run)
        except Exception:
            ts = None
        if ts:
            store.set_source_ts(conn, row["id"], ts)
            filled += 1

    # Forzar re-sync de los items con reminder vivo (reminder_id presente → delete+recreate).
    resynced = 0
    for row in conn.execute(
        "SELECT id FROM items WHERE status='open' AND kind='accion' AND reminder_id IS NOT NULL"
    ).fetchall():
        store.mark_for_resync(conn, row["id"])
        resynced += 1

    # Pass 2: re-pushea (borra el reminder viejo + recrea con notas enriquecidas).
    reminders_sync.sync(conn, run=run)
    return {"source_ts_filled": filled, "resynced": resynced}
```

- [ ] **Step 5: Wire the CLI command**

En `alfredo/cli.py`, cambiar la línea de import (línea 8) para incluir `backfill`:

```python
from alfredo import backfill, classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
```

Agregar la función (después de `_cmd_dedupe`):

```python
def _cmd_backfill_refs(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    try:
        res = backfill.backfill_refs(conn)
    except Exception as e:
        print(f"backfill-refs falló: {e}", file=sys.stderr)
        return 1
    print(f"source_ts_backfilleados={res['source_ts_filled']} "
          f"re-sincronizados={res['resynced']}")
    return 0
```

Registrar el subparser en `main` (después del bloque `pdd` de `dedupe`):

```python
    pbr = sub.add_parser("backfill-refs",
                         help="backfill one-time de refs (hora WhatsApp / link email)")
    pbr.set_defaults(func=_cmd_backfill_refs)
```

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (todos: los nuevos de Fase 4 + los existentes).

- [ ] **Step 7: Commit**

```bash
git add alfredo/sources/whatsapp.py alfredo/backfill.py alfredo/cli.py tests/test_whatsapp_source.py tests/test_backfill.py tests/test_cli.py
git commit -m "feat: comando backfill-refs (recupera ts de WhatsApp vía wacli + re-sync enriquecido)"
```

---

## Self-Review

**1. Spec coverage** (`docs/superpowers/specs/2026-06-21-traceable-refs-design.md`):

| Spec | Task |
|------|------|
| §3.1 columna `source_ts` + migración | Task 1 |
| §3.6 `config.gmail_account_index` | Task 1 |
| §3.2 `apply_verdicts` persiste source_ts; `set_source_ts`, `mark_for_resync` | Task 2 |
| §3.3 `build_notes` (firma + WhatsApp/email) + push query | Task 3 |
| §3.5 timezone BA (`_local_hhmm`) | Task 3 |
| §3.4 URL Gmail `rfc822msgid` (`_gmail_url`, encode, omisión sin `@`) | Task 3 |
| §3.7 backfill (pass1 reconcile → wacli ts → mark_for_resync solo con reminder_id → pass2) | Task 4 |
| §3.7 `wacli messages show` | Task 4 (`whatsapp.fetch_message_ts`) |
| §3.8 CLI `backfill-refs` | Task 4 |
| §5 testing (notas, helpers, persistencia, backfill, aislamiento wacli, regresión) | Tasks 1-4 |

Sin gaps.

**2. Placeholder scan:** sin TODO/TBD; todo el código completo e inline.

**3. Type consistency:** `build_notes(detail, channel_name, item_id, *, kind, source_ts=None, source_ref=None)` — definida en Task 3, usada por el push del mismo task. `_local_hhmm`/`_gmail_url` definidas y usadas en Task 3. `set_source_ts(conn, item_id, source_ts)`, `mark_for_resync(conn, item_id)` (Task 2) usadas por `backfill_refs` (Task 4). `fetch_message_ts(chat, msg_id, *, run)` (Task 4) usada por `backfill_refs`. `config.gmail_account_index() -> str` (Task 1) usada por `_gmail_url` (Task 3). `backfill.backfill_refs(conn, *, run)` (Task 4) usada por la CLI. Firmas consistentes.

**Nota migración:** `source_ts` es TEXT opcional → `db._migrate` la agrega a DBs viejas; sin reescritura de schema. El backfill hace dos pasadas de `reminders_sync.sync` (reconcile primero para no duplicar reminders).

**Closeout (post-merge, manual):** correr `alfredo backfill-refs` una vez para enriquecer los reminders actuales (recupera la hora de los WhatsApp viejos vía wacli y reconstruye los links de email).

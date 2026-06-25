# Alfredo — Reminders Sync (Fase 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sincronizar los action items (`accion`/`open`) de Alfredo con una lista dedicada de Mac Reminders ("Alfredo"), two-way (completar→done, borrar→dismiss), con urgencia como prioridad, vía `reminders-cli`.

**Architecture:** Módulo nuevo `alfredo/reminders.py` que wrappea la CLI `reminders` detrás del `run` inyectable (igual que wacli/gws → testeable con fakes). Orquestador `alfredo/reminders_sync.py` que reconcilia (lee la lista, mapea por marcador `[alfredo:<id>]` en las notas) y pushea. Migración idempotente agrega columnas a `items`. El classifier suma un campo `urgency`. El paso `reminders_sync` se inserta en `run_pipeline` después de `store`, con aislamiento de errores; el notifier WhatsApp se recorta a dudosos + avisos próximos.

**Tech Stack:** Python 3.14 (stdlib: `sqlite3`, `subprocess`, `json`, `re`), `pytest` (dev), CLI externa `reminders` (`keith/reminders-cli`), además de `wacli`/`gws-personal`/`claude` de Fase 1.

## Global Constraints

- Todo el código vive en `/Users/ramiroaraujo/Development/alfredo`. Se construye sobre Fase 1 (módulos existentes: `config`, `shell`, `db`, `sources/*`, `collector`, `classifier`, `store`, `notifier`, `cli`).
- Idioma del proyecto: español (Argentina).
- Runtime: stdlib de Python + CLIs externas (`wacli`, `gws-personal`, `claude`, y ahora `reminders`). `pytest` es dev-only.
- Tests con `.venv/bin/python -m pytest` desde la raíz del repo. El borde `reminders` se testea con `run` fake (sin tocar la app real ni requerir reminders-cli instalado).
- Privacidad: ningún dato familiar real en archivos trackeados; tests 100% sintéticos. El `local_config` fixture y los fixtures JSON ya existen.
- Lista de Reminders: nombre exacto **"Alfredo"**.
- Sync two-way: completar reminder → item `done`; borrar reminder → item `dismissed`. SQLite es source of truth.
- Mapeo item↔reminder: marcador `[alfredo:<item_id>]` embebido en las notas del reminder.
- Urgencia → `--priority` de reminders-cli (acepta `none|low|medium|high` directo).
- `reminders_sync` NO debe abortar el pipeline si la CLI/TCC falla: try/except, loguear a stderr, seguir.
- Binario configurable: `config.REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")`.
- reminders-cli JSON (`show --format json --include-completed`) emite por reminder: `externalId`, `isCompleted`, `notes`, `title`, `priority`, `dueDate`, `completionDate` (verificado en el source). `complete`/`delete` aceptan el `externalId`. `new-list <name>` crea lista. `add <list> <title> --notes --due-date --priority` crea.

---

### Task 1: Migración de schema (columnas reminder/urgency)

**Files:**
- Modify: `alfredo/schema.sql` (items: + columnas para DBs nuevas)
- Modify: `alfredo/db.py` (agregar `_migrate(conn)` idempotente, llamarlo desde `init_db`)
- Test: `tests/test_db.py` (agregar 2 tests)

**Interfaces:**
- Consumes: `db.connect`, `db.init_db` (de Fase 1).
- Produces: `items` tiene columnas `reminder_id TEXT`, `reminder_synced_at TEXT`, `urgency TEXT`. `init_db` migra DBs viejas idempotentemente.

- [ ] **Step 1: Agregar las columnas a `alfredo/schema.sql`** (en el `CREATE TABLE items`, antes de `created_at`)

Reemplazar la línea `  source_excerpt TEXT,` por:

```sql
  source_excerpt TEXT,
  reminder_id    TEXT,
  reminder_synced_at TEXT,
  urgency        TEXT,
```

- [ ] **Step 2: Escribir el test que falla — agregar a `tests/test_db.py`**

```python
def test_init_db_has_reminder_columns(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols


def test_migrate_adds_columns_to_old_items_table(tmp_db):
    conn = db.connect()
    # Simula un schema viejo de items sin las columnas nuevas. Incluye status y
    # due_date porque schema.sql crea índices sobre esas columnas (idx_items_status,
    # idx_items_due) y el executescript incondicional de init_db los recrea.
    conn.executescript(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
        "kind TEXT, status TEXT, title TEXT, due_date TEXT, source_ref TEXT)"
    )
    conn.commit()
    db.init_db(conn)  # debe migrar sin romper
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols
```

- [ ] **Step 3: Correr y verificar que fallan**

Run: `.venv/bin/python -m pytest tests/test_db.py -k "reminder_columns or migrate" -v`
Expected: FAIL (`test_migrate...` falla porque las columnas no se agregan a la tabla vieja; el otro pasa solo si ya editaste schema.sql).

- [ ] **Step 4: Implementar `_migrate` en `alfredo/db.py`**

Agregar la función y llamarla desde `init_db`:

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    """Agrega columnas nuevas a items si faltan (idempotente, para DBs viejas).
    No commitea: init_db es dueño del commit."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    for name, decl in _ITEM_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")
```

Modificar `init_db` para llamar a `_migrate` al final. **Importante:** el `executescript` es INCONDICIONAL (no ramificar según si `items` existe). Es seguro porque `schema.sql` usa `CREATE TABLE/INDEX IF NOT EXISTS` y todos los índices son sobre columnas que ya existen en DBs reales:

```python
def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA.read_text())
    _migrate(conn)
    conn.commit()
```

- [ ] **Step 5: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_db.py -v`
Expected: PASS (todos los de db, incluidos los 2 nuevos).

- [ ] **Step 6: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py tests/test_db.py
git commit -m "feat: migración de items (reminder_id, reminder_synced_at, urgency)"
```

---

### Task 2: Campo `urgency` en el classifier

**Files:**
- Modify: `alfredo/classifier_prompt.md` (rúbrica: + campo urgency)
- Modify: `alfredo/classifier.py` (Verdict + mapeo)
- Test: `tests/test_classifier.py` (agregar 2 tests)

**Interfaces:**
- Consumes: `classifier.classify`, `classifier.Verdict` (de Fase 1).
- Produces: `Verdict.urgency: str` (uno de `none|low|medium|high`, default `"none"`). El prompt pide `urgency`.

- [ ] **Step 1: Actualizar `alfredo/classifier_prompt.md`**

En el objeto de campos, reemplazar la línea que termina en `"agent_question": "<solo si dudoso, sino null>"}` por:

```
 "confidence": 0.0, "agent_question": "<solo si dudoso, sino null>",
 "urgency": "none|low|medium|high"}
```

Y agregar, antes de la línea `SALIDA: SOLO un array JSON válido.`, este bloque:

```
Urgencia (campo `urgency`): juzgá por tono y deadlines, aunque no haya fecha:
- "high": vencido, hoy, "urgente", "antes del viernes", "sin falta".
- "medium": esta semana, fecha próxima, importante pero no inmediato.
- "low": sin apuro, "cuando puedas".
- "none": ruido o sin urgencia (avisos sin acción).
```

- [ ] **Step 2: Escribir el test que falla — agregar a `tests/test_classifier.py`**

```python
def _envelope(rows):
    import json
    return json.dumps({"is_error": False, "result": json.dumps(rows)})


def test_classify_extracts_urgency():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "accion", "title": "T",
                           "urgency": "high", "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "high"


def test_classify_urgency_defaults_none():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "accion", "title": "T",
                           "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "none"
```

- [ ] **Step 3: Correr y verificar que fallan**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -k urgency -v`
Expected: FAIL (`Verdict` no tiene `urgency`).

- [ ] **Step 4: Implementar en `alfredo/classifier.py`**

Agregar el campo al dataclass `Verdict` (después de `agent_question`):

```python
    agent_question: str | None = None
    urgency: str = "none"
```

En `_classify_chunk`, dentro del `verdicts.append(Verdict(...))`, agregar el mapeo de urgency. Reemplazar la construcción del Verdict por:

```python
        urgency = (r.get("urgency") or "none").lower()
        if urgency not in ("none", "low", "medium", "high"):
            urgency = "none"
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
            urgency=urgency,
        ))
```

- [ ] **Step 5: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -v`
Expected: PASS (los previos + 2 nuevos).

- [ ] **Step 6: Commit**

```bash
git add alfredo/classifier_prompt.md alfredo/classifier.py tests/test_classifier.py
git commit -m "feat: classifier juzga urgency (none/low/medium/high)"
```

---

### Task 3: Persistir `urgency` + helpers de reminder en store

**Files:**
- Modify: `alfredo/store.py` (apply_verdicts persiste urgency; + `mark_reminder_pushed`, `set_reminder_id`)
- Test: `tests/test_store.py` (agregar 3 tests)

**Interfaces:**
- Consumes: `store.apply_verdicts` (de Fase 1), `classifier.Verdict` (ahora con `urgency`).
- Produces:
  - `apply_verdicts` guarda `urgency` en `items`.
  - `store.mark_reminder_pushed(conn, item_id: int) -> None` — setea `reminder_synced_at = datetime('now')`.
  - `store.set_reminder_id(conn, item_id: int, reminder_id: str) -> None` — setea `reminder_id`.

- [ ] **Step 1: Escribir el test que falla — agregar a `tests/test_store.py`**

```python
def test_apply_verdicts_persists_urgency(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    v = [Verdict(source_ref="M1", kind="accion", status="open",
                 title="T", confidence=0.9, urgency="high")]
    store.apply_verdicts(conn, cands, v)
    row = conn.execute("SELECT urgency FROM items WHERE source_ref='M1'").fetchone()
    assert row["urgency"] == "high"


def test_mark_reminder_pushed_sets_synced_at(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    row = conn.execute("SELECT reminder_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_synced_at"] is not None


def test_set_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="accion", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_reminder_id(conn, iid, "EXT-123")
    row = conn.execute("SELECT reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_id"] == "EXT-123"
```

- [ ] **Step 2: Correr y verificar que fallan**

Run: `.venv/bin/python -m pytest tests/test_store.py -k "urgency or reminder" -v`
Expected: FAIL (urgency no se persiste; funciones no existen).

- [ ] **Step 3: Implementar en `alfredo/store.py`**

En `apply_verdicts`, agregar `urgency` a la columna y al value del INSERT. Reemplazar el bloque INSERT por:

```python
        cur = conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time,
                location, amount, who, confidence, agent_question,
                source_ref, source_excerpt, urgency)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO NOTHING""",
            (channel["id"], v.kind, v.status, v.title, v.detail, v.due_date,
             v.due_time, v.location, v.amount, v.who, v.confidence,
             v.agent_question, cand.source_ref, cand.excerpt, v.urgency),
        )
```

Agregar al final del archivo:

```python
def mark_reminder_pushed(conn, item_id: int) -> None:
    conn.execute(
        "UPDATE items SET reminder_synced_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    conn.commit()


def set_reminder_id(conn, item_id: int, reminder_id: str) -> None:
    conn.execute("UPDATE items SET reminder_id=? WHERE id=?", (reminder_id, item_id))
    conn.commit()
```

- [ ] **Step 4: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: PASS (previos + 3 nuevos).

- [ ] **Step 5: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat: store persiste urgency + helpers de reminder (pushed/id)"
```

---

### Task 4: Wrapper `alfredo/reminders.py` (CLI)

**Files:**
- Modify: `alfredo/config.py` (+ `REMINDERS_BIN`)
- Create: `alfredo/reminders.py`
- Test: `tests/test_reminders.py`

**Interfaces:**
- Consumes: `config.REMINDERS_BIN`, `alfredo.shell.run_cmd`, `alfredo.sources.base.Runner`.
- Produces:
  - `reminders.LIST_NAME = "Alfredo"`
  - `reminders.ensure_list(*, run=run_cmd) -> None`
  - `reminders.add_reminder(*, title, notes, due_date, due_time, priority, run=run_cmd) -> None`
  - `reminders.list_reminders(*, run=run_cmd) -> list[dict]` → `[{external_id, is_completed, notes, title}]`
  - `reminders.complete_reminder(external_id, *, run=run_cmd) -> None`
  - `reminders.delete_reminder(external_id, *, run=run_cmd) -> None`

- [ ] **Step 1: Agregar `REMINDERS_BIN` a `alfredo/config.py`**

Después de `CLAUDE_BIN = ...`:

```python
REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")
```

- [ ] **Step 2: Escribir el test que falla — `tests/test_reminders.py`**

```python
import json

from alfredo import reminders


def test_ensure_list_creates_when_missing():
    calls = []
    def run(args):
        calls.append(args)
        if "show-lists" in args:
            return "Groceries\nRecordatorios\n"
        return ""
    reminders.ensure_list(run=run)
    assert any("new-list" in c and "Alfredo" in c for c in calls)


def test_ensure_list_skips_when_present():
    calls = []
    def run(args):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\nGroceries\n"
        return ""
    reminders.ensure_list(run=run)
    assert not any("new-list" in c for c in calls)


def test_add_reminder_builds_args_with_due_and_priority():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.add_reminder(title="Pagar cuota", notes="vía X\n[alfredo:1]",
                           due_date="2026-06-25", due_time="09:00",
                           priority="high", run=run)
    a = captured[0]
    assert a[:3] == [reminders.config.REMINDERS_BIN, "add", "Alfredo"]
    assert "Pagar cuota" in a
    assert "--priority" in a and a[a.index("--priority") + 1] == "high"
    assert "--due-date" in a and a[a.index("--due-date") + 1] == "2026-06-25 09:00"
    assert "--notes" in a and "[alfredo:1]" in a[a.index("--notes") + 1]


def test_add_reminder_omits_due_when_none():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.add_reminder(title="T", notes="n", due_date=None, due_time=None,
                           priority="none", run=run)
    assert "--due-date" not in captured[0]


def test_list_reminders_parses_json():
    def run(args):
        return json.dumps([
            {"externalId": "E1", "isCompleted": True, "notes": "x [alfredo:5]", "title": "T1"},
            {"externalId": "E2", "isCompleted": False, "notes": "", "title": "T2"},
        ])
    out = reminders.list_reminders(run=run)
    assert out[0] == {"external_id": "E1", "is_completed": True,
                      "notes": "x [alfredo:5]", "title": "T1"}
    assert out[1]["is_completed"] is False


def test_list_reminders_empty_output():
    assert reminders.list_reminders(run=lambda args: "") == []


def test_complete_and_delete_use_external_id():
    captured = []
    def run(args):
        captured.append(args)
        return ""
    reminders.complete_reminder("E9", run=run)
    reminders.delete_reminder("E9", run=run)
    assert captured[0] == [reminders.config.REMINDERS_BIN, "complete", "Alfredo", "E9"]
    assert captured[1] == [reminders.config.REMINDERS_BIN, "delete", "Alfredo", "E9"]
```

- [ ] **Step 3: Correr y verificar que falla**

Run: `.venv/bin/python -m pytest tests/test_reminders.py -v`
Expected: FAIL (`No module named 'alfredo.reminders'`).

- [ ] **Step 4: Implementar `alfredo/reminders.py`**

```python
"""Wrapper de reminders-cli (keith/reminders-cli) detrás del run inyectable."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

LIST_NAME = "Alfredo"
_PRIORITIES = ("none", "low", "medium", "high")


def ensure_list(*, run: Runner = run_cmd) -> None:
    out = run([config.REMINDERS_BIN, "show-lists"])
    names = {line.strip() for line in out.splitlines()}
    if LIST_NAME not in names:
        run([config.REMINDERS_BIN, "new-list", LIST_NAME])


def add_reminder(*, title: str, notes: str, due_date, due_time,
                 priority: str, run: Runner = run_cmd) -> None:
    prio = priority if priority in _PRIORITIES else "none"
    args = [config.REMINDERS_BIN, "add", LIST_NAME, title,
            "--notes", notes, "--priority", prio]
    if due_date:
        due = f"{due_date} {due_time}" if due_time else due_date
        args += ["--due-date", due]
    run(args)


def list_reminders(*, run: Runner = run_cmd) -> list[dict]:
    raw = run([config.REMINDERS_BIN, "show", LIST_NAME,
               "--format", "json", "--include-completed"])
    if not raw.strip():
        return []
    return [
        {
            "external_id": r.get("externalId"),
            "is_completed": bool(r.get("isCompleted")),
            "notes": r.get("notes") or "",
            "title": r.get("title") or "",
        }
        for r in json.loads(raw)
    ]


def complete_reminder(external_id: str, *, run: Runner = run_cmd) -> None:
    run([config.REMINDERS_BIN, "complete", LIST_NAME, external_id])


def delete_reminder(external_id: str, *, run: Runner = run_cmd) -> None:
    run([config.REMINDERS_BIN, "delete", LIST_NAME, external_id])
```

- [ ] **Step 5: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_reminders.py -v`
Expected: PASS (7 passed).

- [ ] **Step 6: Commit**

```bash
git add alfredo/config.py alfredo/reminders.py tests/test_reminders.py
git commit -m "feat: wrapper reminders-cli (ensure_list/add/list/complete/delete)"
```

---

### Task 5: Orquestador `alfredo/reminders_sync.py`

**Files:**
- Create: `alfredo/reminders_sync.py`
- Test: `tests/test_reminders_sync.py`

**Interfaces:**
- Consumes: `reminders.*`, `store.mark_item`, `store.mark_reminder_pushed`, `store.set_reminder_id`, `db` (conn), `Runner`.
- Produces:
  - `reminders_sync.sync(conn, *, run=run_cmd) -> dict` con `{"pushed": int, "done": int, "dismissed": int}`.
  - `reminders_sync.build_notes(detail, channel_name, item_id) -> str` (helper, marcador `[alfredo:<id>]`).

- [ ] **Step 1: Escribir el test que falla — `tests/test_reminders_sync.py`**

```python
import json

from alfredo import db, reminders_sync, store
from alfredo.classifier import Verdict
from alfredo.sources.base import Candidate


def _setup(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    db.upsert_channel(conn, kind="whatsapp", ext_id="x@g.us", name="Grupo X", tier="core")
    return conn


def _accion(conn, ref, title, urgency="none"):
    store.apply_verdicts(conn,
        [Candidate.from_text(channel_kind="whatsapp", channel_ext_id="x@g.us",
            channel_name="Grupo X", source_ref=ref, sender="J",
            ts="2026-06-20T10:00:00Z", text="t")],
        [Verdict(source_ref=ref, kind="accion", status="open", title=title,
                 confidence=0.9, urgency=urgency)])
    return conn.execute("SELECT id FROM items WHERE source_ref=?", (ref,)).fetchone()[0]


def make_run(list_json, calls):
    def run(args, **kw):
        calls.append(args)
        if "show-lists" in args:
            return "Alfredo\n"
        if "show" in args and "--format" in args:
            return list_json
        return ""
    return run


def test_sync_pushes_open_accion(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "Pagar cuota", urgency="high")
    calls = []
    res = reminders_sync.sync(conn, run=make_run("[]", calls))
    assert res["pushed"] == 1
    # se marcó como pusheado
    assert conn.execute("SELECT reminder_synced_at FROM items WHERE id=?",
                        (iid,)).fetchone()[0] is not None
    # el add lleva el marcador y la prioridad
    add = [c for c in calls if "add" in c][0]
    assert f"[alfredo:{iid}]" in add[add.index("--notes") + 1]
    assert add[add.index("--priority") + 1] == "high"


def test_sync_reconcile_completed_marks_done(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    lst = json.dumps([{"externalId": "E1", "isCompleted": True,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    reminders_sync.sync(conn, run=make_run(lst, []))
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "done"


def test_sync_reconcile_deleted_marks_dismissed(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    # lista vacía → el reminder fue borrado
    reminders_sync.sync(conn, run=make_run("[]", []))
    assert conn.execute("SELECT status FROM items WHERE id=?",
                        (iid,)).fetchone()[0] == "dismissed"


def test_sync_backfills_external_id(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    lst = json.dumps([{"externalId": "EXT-7", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    reminders_sync.sync(conn, run=make_run(lst, []))
    row = conn.execute("SELECT status, reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["status"] == "open" and row["reminder_id"] == "EXT-7"


def test_sync_forward_completes_done_item(tmp_db):
    conn = _setup(tmp_db)
    iid = _accion(conn, "M1", "T")
    store.mark_reminder_pushed(conn, iid)
    store.mark_item(conn, iid, "done")  # marcado done por CLI
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("complete" in c and "E1" in c for c in calls)
```

- [ ] **Step 2: Correr y verificar que falla**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: FAIL (`No module named 'alfredo.reminders_sync'`).

- [ ] **Step 3: Implementar `alfredo/reminders_sync.py`**

```python
"""Orquestador de sincronización con Mac Reminders (two-way)."""
from __future__ import annotations

import re

from alfredo import reminders, store
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

_MARKER = re.compile(r"\[alfredo:(\d+)\]")


def build_notes(detail, channel_name: str, item_id: int) -> str:
    parts = []
    if detail:
        parts.append(detail)
    parts.append(f"vía {channel_name}")
    parts.append(f"[alfredo:{item_id}]")
    return "\n".join(parts)


def sync(conn, *, run: Runner = run_cmd) -> dict:
    reminders.ensure_list(run=run)

    by_item: dict[int, dict] = {}
    for r in reminders.list_reminders(run=run):
        m = _MARKER.search(r["notes"])
        if m:
            by_item[int(m.group(1))] = r

    pushed = done = dismissed = 0

    # Reconcile (reverse): items pusheados que siguen open en Alfredo.
    for row in conn.execute(
        "SELECT id, reminder_id FROM items "
        "WHERE reminder_synced_at IS NOT NULL AND status='open'"
    ).fetchall():
        rem = by_item.get(row["id"])
        if rem is None:
            store.mark_item(conn, row["id"], "dismissed")
            dismissed += 1
        elif rem["is_completed"]:
            store.mark_item(conn, row["id"], "done")
            done += 1
        elif not row["reminder_id"] and rem["external_id"]:
            store.set_reminder_id(conn, row["id"], rem["external_id"])

    # Forward de acciones por CLI: items done/dismissed cuyo reminder sigue vivo sin reflejar.
    for row in conn.execute(
        "SELECT id, status FROM items "
        "WHERE status IN ('done','dismissed') AND reminder_synced_at IS NOT NULL"
    ).fetchall():
        rem = by_item.get(row["id"])
        if rem is None:
            continue
        if row["status"] == "done" and not rem["is_completed"]:
            reminders.complete_reminder(rem["external_id"], run=run)
        elif row["status"] == "dismissed":
            reminders.delete_reminder(rem["external_id"], run=run)

    # Push (forward): acciones open sin pushear.
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='accion' AND i.reminder_synced_at IS NULL"
    ).fetchall():
        reminders.add_reminder(
            title=row["title"],
            notes=build_notes(row["detail"], row["channel"], row["id"]),
            due_date=row["due_date"],
            due_time=row["due_time"],
            priority=row["urgency"] or "none",
            run=run,
        )
        store.mark_reminder_pushed(conn, row["id"])
        pushed += 1

    return {"pushed": pushed, "done": done, "dismissed": dismissed}
```

- [ ] **Step 4: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: PASS (5 passed).

- [ ] **Step 5: Commit**

```bash
git add alfredo/reminders_sync.py tests/test_reminders_sync.py
git commit -m "feat: reminders_sync (reconcile two-way + push de acciones)"
```

---

### Task 6: Recortar el notifier (WhatsApp solo "a revisar")

**Files:**
- Modify: `alfredo/notifier.py` (build_digest: solo pending_review + avisos próximos)
- Test: `tests/test_notifier.py` (actualizar tests)

**Interfaces:**
- Consumes: `notifier.build_digest`, `notifier.notify` (de Fase 1).
- Produces: `build_digest` cuenta `pending_review` + items `aviso`/`open` con `due_date` dentro de `DUE_SOON_DAYS`. Las acciones ya NO se cuentan (van a Reminders).

- [ ] **Step 1: Actualizar el test existente y agregar uno — en `tests/test_notifier.py`**

Reemplazar `test_build_digest_counts_review_and_due_soon` por:

```python
def test_build_digest_counts_review_and_due_soon_avisos(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1"), _cand("M2")], [
        Verdict(source_ref="M1", kind="dudoso", status="pending_review",
                title="¿Reunión?", confidence=0.4, agent_question="¿quién?"),
        Verdict(source_ref="M2", kind="aviso", status="open",
                title="Acto fin de año", due_date="2026-06-22", confidence=0.9),
    ])
    digest = notifier.build_digest(conn, today="2026-06-21")
    assert "1 para revisar" in digest
    assert "vence" in digest
    assert "Acto fin de año" in digest


def test_build_digest_ignores_open_acciones(tmp_db):
    conn = _setup(tmp_db)
    # Una acción open con fecha próxima NO debe disparar el digest (va a Reminders).
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="accion", status="open",
                title="Pagar algo", due_date="2026-06-22", confidence=0.9)])
    assert notifier.build_digest(conn, today="2026-06-21") is None
```

- [ ] **Step 2: Correr y verificar que falla**

Run: `.venv/bin/python -m pytest tests/test_notifier.py -k "avisos or ignores" -v`
Expected: FAIL (`test_build_digest_ignores_open_acciones` falla: hoy una acción con due_date cuenta).

- [ ] **Step 3: Implementar el cambio en `alfredo/notifier.py`**

En `build_digest`, reemplazar la query `due_rows` por una que filtre `kind='aviso'`:

```python
    due_rows = conn.execute(
        """SELECT title, due_date FROM items
           WHERE status='open' AND kind='aviso' AND due_date IS NOT NULL
             AND due_date >= ? AND due_date <= ?
           ORDER BY due_date ASC""",
        (today, soon),
    ).fetchall()
```

(El resto de `build_digest` y `notify` queda igual: cuenta `review` = `pending_review`, y arma el digest si hay algo.)

- [ ] **Step 4: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_notifier.py -v`
Expected: PASS (los de notifier, con los tests actualizados).

- [ ] **Step 5: Commit**

```bash
git add alfredo/notifier.py tests/test_notifier.py
git commit -m "feat: notifier WhatsApp solo cuenta dudosos + avisos próximos"
```

---

### Task 7: Integrar `reminders_sync` en el pipeline

**Files:**
- Modify: `alfredo/cli.py` (`run_pipeline`: + paso reminders_sync con aislamiento de errores)
- Test: `tests/test_cli.py` (actualizar el end-to-end)

**Interfaces:**
- Consumes: `reminders_sync.sync`, `cli.run_pipeline` (de Fase 1).
- Produces: `run_pipeline` corre `reminders_sync.sync` después de `advance_watermarks` (try/except), antes de `notify`. Devuelve `{"candidates","items","reminders","notified"}`.

- [ ] **Step 1: Actualizar el test end-to-end — en `tests/test_cli.py`**

Reemplazar el cuerpo de la función `run` dentro de `test_run_pipeline_end_to_end` y agregar la aserción de reminders. La nueva versión completa del test:

```python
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
        if args[0].endswith("reminders") or args[0] == "reminders":
            if "show-lists" in args:
                return "Alfredo\n"
            if "show" in args and "--format" in args:
                return "[]"
            return ""
        return "{}"

    res = cli.run_pipeline(conn, run=run,
                           now=datetime(2026, 6, 21, tzinfo=timezone.utc))
    assert res["items"] >= 1
    # La acción clasificada se pusheó a Reminders.
    assert res["reminders"]["pushed"] >= 1
    assert conn.execute(
        "SELECT count(*) FROM items WHERE reminder_synced_at IS NOT NULL"
    ).fetchone()[0] >= 1
```

- [ ] **Step 2: Correr y verificar que falla**

Run: `.venv/bin/python -m pytest tests/test_cli.py::test_run_pipeline_end_to_end -v`
Expected: FAIL (`res["reminders"]` no existe).

- [ ] **Step 3: Implementar en `alfredo/cli.py`**

Agregar el import al inicio (con los otros imports de alfredo):

```python
import sys

from alfredo import classifier, collector, db, discovery, notifier, reminders_sync, store
```

(Si `import sys` ya está, no duplicar; agregar `reminders_sync` a la línea de imports de alfredo.)

Reemplazar el cuerpo de `run_pipeline` por:

```python
def run_pipeline(conn, *, run: Runner = run_cmd, now=None, notify: bool = True) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")

    discovery.discover_whatsapp_channels(conn, run=run)
    cands = collector.collect_new(conn, run=run, now=now)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run)
    res = store.apply_verdicts(conn, cands, verdicts)
    store.advance_watermarks(conn, cands)

    sync_res = {"pushed": 0, "done": 0, "dismissed": 0}
    try:
        sync_res = reminders_sync.sync(conn, run=run)
    except Exception as e:  # no abortar el pipeline si Reminders/TCC falla
        print(f"reminders_sync falló (¿permiso de Recordatorios?): {e}", file=sys.stderr)

    notified = notifier.notify(conn, today=today, run=run) if notify else False
    return {"candidates": len(cands), "items": res["inserted"],
            "reminders": sync_res, "notified": notified}
```

- [ ] **Step 4: Correr y verificar que pasan**

Run: `.venv/bin/python -m pytest tests/test_cli.py -v`
Expected: PASS (incluido el end-to-end actualizado).

- [ ] **Step 5: Correr toda la suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (todos: Fase 1 + Fase 2).

- [ ] **Step 6: Commit**

```bash
git add alfredo/cli.py tests/test_cli.py
git commit -m "feat: integrar reminders_sync en run_pipeline (con aislamiento de errores)"
```

---

### Task 8: Closeout — instalar reminders-cli, validar, cron, merge (MANUAL, con el usuario)

> Esta tarea tiene **efectos reales** (instala software, modifica el LaunchAgent, corre el pipeline real que escribe en Reminders y manda WhatsApp). **No la ejecuta un subagente**: se hace interactivamente con el usuario. Pasos:

- [ ] **Step 1: Instalar reminders-cli**

Run: `brew install keith/formulae/reminders-cli`
Expected: instala el binario `reminders`. Verificar: `reminders --help`.

- [ ] **Step 2: Conceder permiso TCC (interactivo)**

Run: `reminders show-lists`
Expected: macOS pide permiso para acceder a Recordatorios → conceder. Después lista las listas existentes.

- [ ] **Step 3: Corrida real de validación**

Run: `cd /Users/ramiroaraujo/Development/alfredo && .venv/bin/python -m alfredo run`
Expected: crea la lista "Alfredo", pushea las ~13 acciones open con prioridad. Verificar en Reminders.app que aparecen con título/fecha/prioridad. Verificar `reminders_sync` en la salida (`pushed` > 0).

- [ ] **Step 4: Validar two-way**

Completar 1 reminder en Reminders.app, borrar otro. Correr de nuevo:
Run: `.venv/bin/python -m alfredo run`
Expected: el completado → item `done`; el borrado → item `dismissed`. Verificar: `.venv/bin/python -m alfredo items --status done` y `--status dismissed`.

- [ ] **Step 5: Cron (Task 12 de Fase 1, diferido) — wrapper + LaunchAgent**

Seguir Task 12 del plan de Fase 1 (`docs/superpowers/plans/2026-06-21-alfredo-fase1-mvp.md`): crear `scripts/alfredo-cron.sh` (sync wacli → `python -m alfredo run`), backup del plist, modificar `ProgramArguments` del LaunchAgent `com.ramiroaraujo.wacli-sync` para llamar al wrapper, recargar, disparo manual de validación. **Nota TCC:** confirmar que el permiso de Recordatorios funciona desde el contexto del LaunchAgent (correr el wrapper a mano primero; si falla por TCC, conceder permiso al proceso correspondiente).

- [ ] **Step 6: Merge a main**

```bash
cd /Users/ramiroaraujo/Development/alfredo
git checkout main
git merge --no-ff alfredo-fase1-mvp -m "merge: Alfredo Fase 1 (MVP) + Fase 2 (Reminders sync)"
```

---

## Self-Review (checklist del autor)

**Spec coverage (2026-06-21-reminders-sync-design.md):**
- §2 scope solo `accion` → Task 5 push filtra `kind='accion'`. ✓
- §2 lista dedicada "Alfredo" → Task 4 `ensure_list`/`LIST_NAME`. ✓
- §2 two-way (completar→done, borrar→dismiss) → Task 5 reconcile. ✓
- §2 tooling reminders-cli → Task 4 wrapper. ✓
- §2 urgencia por classifier → Task 2 (+`urgency`) → Task 5 push `--priority`. ✓
- §2 WhatsApp solo "a revisar" → Task 6. ✓
- §3.2 migración columnas → Task 1. ✓
- §3.3 mapeo `[alfredo:<id>]` + backfill external_id → Task 5 (`build_notes`, `_MARKER`, `set_reminder_id`). ✓
- §3.4 reconcile/forward/push → Task 5. ✓
- §3.5 urgencia→prioridad → Task 4 `add_reminder` `--priority` + Task 5 pasa `urgency`. ✓
- §3.6 contenido reminder (notas con marcador, due_date+due_time) → Task 4/5. ✓
- §3.7 notifier recortado → Task 6. ✓
- §4 setup/TCC + §5 aislamiento de errores → Task 7 (try/except) + Task 8 (install/permiso). ✓
- §6 testing (borde detrás de run, unit) → cada task. ✓
- §8 cron diferido + merge → Task 8. ✓

**Placeholder scan:** sin TBD/TODO; código y comandos completos. Task 8 es manual por diseño (efectos reales), con pasos concretos.

**Type consistency:** `Verdict.urgency: str` (Task 2) ↔ `apply_verdicts` lo persiste (Task 3) ↔ push lee `i.urgency` y lo pasa como `priority` (Task 5) ↔ `add_reminder(priority=...)` (Task 4). `list_reminders` devuelve `{external_id,is_completed,notes,title}` (Task 4) ↔ consumido en `sync` (Task 5). `mark_reminder_pushed`/`set_reminder_id` (Task 3) ↔ usados en `sync` (Task 5). `run_pipeline` devuelve `reminders` (Task 7) ↔ aserción del test end-to-end (Task 7). Consistente.

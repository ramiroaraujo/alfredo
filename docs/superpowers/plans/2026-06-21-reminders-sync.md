# Alfredo — Reminders Sync (Phase 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sync Alfredo's action items (`action`/`open`) with a dedicated Mac Reminders list ("Alfredo"), two-way (complete→done, delete→dismiss), with urgency as priority, via `reminders-cli`.

**Architecture:** New module `alfredo/reminders.py` that wraps the `reminders` CLI behind the injectable `run` (just like wacli/gws → testable with fakes). Orchestrator `alfredo/reminders_sync.py` that reconciles (reads the list, maps by `[alfredo:<id>]` marker in the notes) and pushes. An idempotent migration adds columns to `items`. The classifier adds an `urgency` field. The `reminders_sync` step is inserted into `run_pipeline` after `store`, with error isolation; the WhatsApp notifier is trimmed down to uncertain items + upcoming notices.

**Tech Stack:** Python 3.14 (stdlib: `sqlite3`, `subprocess`, `json`, `re`), `pytest` (dev), external CLI `reminders` (`keith/reminders-cli`), plus `wacli`/`gws-personal`/`claude` from Phase 1.

## Global Constraints

- All code lives in `/Users/ramiroaraujo/Development/alfredo`. It builds on top of Phase 1 (existing modules: `config`, `shell`, `db`, `sources/*`, `collector`, `classifier`, `store`, `notifier`, `cli`).
- Project language: Spanish (Argentina).
- Runtime: Python stdlib + external CLIs (`wacli`, `gws-personal`, `claude`, and now `reminders`). `pytest` is dev-only.
- Tests run with `.venv/bin/python -m pytest` from the repo root. The `reminders` edge is tested with a fake `run` (without touching the real app or requiring reminders-cli to be installed).
- Privacy: no real family data in tracked files; tests are 100% synthetic. The `local_config` fixture and the JSON fixtures already exist.
- Reminders list: exact name **"Alfredo"**.
- Two-way sync: complete reminder → item `done`; delete reminder → item `dismissed`. SQLite is the source of truth.
- item↔reminder mapping: `[alfredo:<item_id>]` marker embedded in the reminder's notes.
- Urgency → reminders-cli's `--priority` (accepts `none|low|medium|high` directly).
- `reminders_sync` must NOT abort the pipeline if the CLI/TCC fails: try/except, log to stderr, continue.
- Configurable binary: `config.REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")`.
- reminders-cli JSON (`show --format json --include-completed`) emits per reminder: `externalId`, `isCompleted`, `notes`, `title`, `priority`, `dueDate`, `completionDate` (verified in the source). `complete`/`delete` accept the `externalId`. `new-list <name>` creates a list. `add <list> <title> --notes --due-date --priority` creates one.

---

### Task 1: Schema migration (reminder/urgency columns)

**Files:**
- Modify: `alfredo/schema.sql` (items: + columns for new DBs)
- Modify: `alfredo/db.py` (add idempotent `_migrate(conn)`, call it from `init_db`)
- Test: `tests/test_db.py` (add 2 tests)

**Interfaces:**
- Consumes: `db.connect`, `db.init_db` (from Phase 1).
- Produces: `items` has columns `reminder_id TEXT`, `reminder_synced_at TEXT`, `urgency TEXT`. `init_db` migrates old DBs idempotently.

- [ ] **Step 1: Add the columns to `alfredo/schema.sql`** (in `CREATE TABLE items`, before `created_at`)

Replace the line `  source_excerpt TEXT,` with:

```sql
  source_excerpt TEXT,
  reminder_id    TEXT,
  reminder_synced_at TEXT,
  urgency        TEXT,
```

- [ ] **Step 2: Write the failing test — add to `tests/test_db.py`**

```python
def test_init_db_has_reminder_columns(tmp_db):
    conn = db.connect()
    db.init_db(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols


def test_migrate_adds_columns_to_old_items_table(tmp_db):
    conn = db.connect()
    # Simulates an old items schema without the new columns. Includes status and
    # due_date because schema.sql creates indexes on those columns (idx_items_status,
    # idx_items_due) and init_db's unconditional executescript recreates them.
    conn.executescript(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
        "kind TEXT, status TEXT, title TEXT, due_date TEXT, source_ref TEXT)"
    )
    conn.commit()
    db.init_db(conn)  # must migrate without breaking
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"reminder_id", "reminder_synced_at", "urgency"} <= cols
```

- [ ] **Step 3: Run and verify they fail**

Run: `.venv/bin/python -m pytest tests/test_db.py -k "reminder_columns or migrate" -v`
Expected: FAIL (`test_migrate...` fails because the columns aren't added to the old table; the other only passes if you already edited schema.sql).

- [ ] **Step 4: Implement `_migrate` in `alfredo/db.py`**

Add the function and call it from `init_db`:

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    """Adds new columns to items if they're missing (idempotent, for old DBs).
    Does not commit: init_db owns the commit."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    for name, decl in _ITEM_COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")
```

Modify `init_db` to call `_migrate` at the end. **Important:** the `executescript` is UNCONDITIONAL (do not branch on whether `items` exists). It's safe because `schema.sql` uses `CREATE TABLE/INDEX IF NOT EXISTS` and all indexes are on columns that already exist in real DBs:

```python
def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA.read_text())
    _migrate(conn)
    conn.commit()
```

- [ ] **Step 5: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_db.py -v`
Expected: PASS (all db tests, including the 2 new ones).

- [ ] **Step 6: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py tests/test_db.py
git commit -m "feat: migrate items (reminder_id, reminder_synced_at, urgency)"
```

---

### Task 2: `urgency` field in the classifier

**Files:**
- Modify: `alfredo/classifier_prompt.md` (rubric: + urgency field)
- Modify: `alfredo/classifier.py` (Verdict + mapping)
- Test: `tests/test_classifier.py` (add 2 tests)

**Interfaces:**
- Consumes: `classifier.classify`, `classifier.Verdict` (from Phase 1).
- Produces: `Verdict.urgency: str` (one of `none|low|medium|high`, default `"none"`). The prompt asks for `urgency`.

- [ ] **Step 1: Update `alfredo/classifier_prompt.md`**

In the fields object, replace the line ending in `"agent_question": "<solo si uncertain, sino null>"}` with:

```
 "confidence": 0.0, "agent_question": "<solo si uncertain, sino null>",
 "urgency": "none|low|medium|high"}
```

And add, before the line `SALIDA: SOLO un array JSON válido.`, this block:

```
Urgencia (campo `urgency`): juzgá por tono y deadlines, aunque no haya fecha:
- "high": vencido, hoy, "urgente", "antes del viernes", "sin falta".
- "medium": esta semana, fecha próxima, importante pero no inmediato.
- "low": sin apuro, "cuando puedas".
- "none": noise o sin urgencia (avisos sin acción).
```

- [ ] **Step 2: Write the failing test — add to `tests/test_classifier.py`**

```python
def _envelope(rows):
    import json
    return json.dumps({"is_error": False, "result": json.dumps(rows)})


def test_classify_extracts_urgency():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "action", "title": "T",
                           "urgency": "high", "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "high"


def test_classify_urgency_defaults_none():
    def run(args, **kw):
        return _envelope([{"ref": "M1", "kind": "action", "title": "T",
                           "confidence": 0.9}])
    v = classifier.classify([_cand("M1", "x")], today="2026-06-21", run=run)
    assert v[0].urgency == "none"
```

- [ ] **Step 3: Run and verify they fail**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -k urgency -v`
Expected: FAIL (`Verdict` doesn't have `urgency`).

- [ ] **Step 4: Implement in `alfredo/classifier.py`**

Add the field to the `Verdict` dataclass (after `agent_question`):

```python
    agent_question: str | None = None
    urgency: str = "none"
```

In `_classify_chunk`, inside the `verdicts.append(Verdict(...))`, add the urgency mapping. Replace the Verdict construction with:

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

- [ ] **Step 5: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -v`
Expected: PASS (the previous ones + 2 new ones).

- [ ] **Step 6: Commit**

```bash
git add alfredo/classifier_prompt.md alfredo/classifier.py tests/test_classifier.py
git commit -m "feat: classifier judges urgency (none/low/medium/high)"
```

---

### Task 3: Persist `urgency` + reminder helpers in store

**Files:**
- Modify: `alfredo/store.py` (apply_verdicts persists urgency; + `mark_reminder_pushed`, `set_reminder_id`)
- Test: `tests/test_store.py` (add 3 tests)

**Interfaces:**
- Consumes: `store.apply_verdicts` (from Phase 1), `classifier.Verdict` (now with `urgency`).
- Produces:
  - `apply_verdicts` saves `urgency` into `items`.
  - `store.mark_reminder_pushed(conn, item_id: int) -> None` — sets `reminder_synced_at = datetime('now')`.
  - `store.set_reminder_id(conn, item_id: int, reminder_id: str) -> None` — sets `reminder_id`.

- [ ] **Step 1: Write the failing test — add to `tests/test_store.py`**

```python
def test_apply_verdicts_persists_urgency(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    v = [Verdict(source_ref="M1", kind="action", status="open",
                 title="T", confidence=0.9, urgency="high")]
    store.apply_verdicts(conn, cands, v)
    row = conn.execute("SELECT urgency FROM items WHERE source_ref='M1'").fetchone()
    assert row["urgency"] == "high"


def test_mark_reminder_pushed_sets_synced_at(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.mark_reminder_pushed(conn, iid)
    row = conn.execute("SELECT reminder_synced_at FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_synced_at"] is not None


def test_set_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_reminder_id(conn, iid, "EXT-123")
    row = conn.execute("SELECT reminder_id FROM items WHERE id=?", (iid,)).fetchone()
    assert row["reminder_id"] == "EXT-123"
```

- [ ] **Step 2: Run and verify they fail**

Run: `.venv/bin/python -m pytest tests/test_store.py -k "urgency or reminder" -v`
Expected: FAIL (urgency isn't persisted; the functions don't exist).

- [ ] **Step 3: Implement in `alfredo/store.py`**

In `apply_verdicts`, add `urgency` to the column and to the INSERT value. Replace the INSERT block with:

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

Add at the end of the file:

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

- [ ] **Step 4: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: PASS (previous ones + 3 new ones).

- [ ] **Step 5: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat: store persists urgency + reminder helpers (pushed/id)"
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

- [ ] **Step 1: Add `REMINDERS_BIN` to `alfredo/config.py`**

After `CLAUDE_BIN = ...`:

```python
REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")
```

- [ ] **Step 2: Write the failing test — `tests/test_reminders.py`**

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

- [ ] **Step 3: Run and verify it fails**

Run: `.venv/bin/python -m pytest tests/test_reminders.py -v`
Expected: FAIL (`No module named 'alfredo.reminders'`).

- [ ] **Step 4: Implement `alfredo/reminders.py`**

```python
"""Wrapper for reminders-cli (keith/reminders-cli) behind the injectable run."""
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

- [ ] **Step 5: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_reminders.py -v`
Expected: PASS (7 passed).

- [ ] **Step 6: Commit**

```bash
git add alfredo/config.py alfredo/reminders.py tests/test_reminders.py
git commit -m "feat: reminders-cli wrapper (ensure_list/add/list/complete/delete)"
```

---

### Task 5: Orchestrator `alfredo/reminders_sync.py`

**Files:**
- Create: `alfredo/reminders_sync.py`
- Test: `tests/test_reminders_sync.py`

**Interfaces:**
- Consumes: `reminders.*`, `store.mark_item`, `store.mark_reminder_pushed`, `store.set_reminder_id`, `db` (conn), `Runner`.
- Produces:
  - `reminders_sync.sync(conn, *, run=run_cmd) -> dict` with `{"pushed": int, "done": int, "dismissed": int}`.
  - `reminders_sync.build_notes(detail, channel_name, item_id) -> str` (helper, `[alfredo:<id>]` marker).

- [ ] **Step 1: Write the failing test — `tests/test_reminders_sync.py`**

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
        [Verdict(source_ref=ref, kind="action", status="open", title=title,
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
    # it was marked as pushed
    assert conn.execute("SELECT reminder_synced_at FROM items WHERE id=?",
                        (iid,)).fetchone()[0] is not None
    # the add carries the marker and the priority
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
    # empty list → the reminder was deleted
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
    store.mark_item(conn, iid, "done")  # marked done via CLI
    lst = json.dumps([{"externalId": "E1", "isCompleted": False,
                       "notes": f"[alfredo:{iid}]", "title": "T"}])
    calls = []
    reminders_sync.sync(conn, run=make_run(lst, calls))
    assert any("complete" in c and "E1" in c for c in calls)
```

- [ ] **Step 2: Run and verify it fails**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: FAIL (`No module named 'alfredo.reminders_sync'`).

- [ ] **Step 3: Implement `alfredo/reminders_sync.py`**

```python
"""Orchestrator for syncing with Mac Reminders (two-way)."""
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

    # Reconcile (reverse): pushed items that are still open in Alfredo.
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

    # Forward of CLI-driven actions: done/dismissed items whose reminder is still alive and not reflected.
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

    # Push (forward): open actions not yet pushed.
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='action' AND i.reminder_synced_at IS NULL"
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

- [ ] **Step 4: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -v`
Expected: PASS (5 passed).

- [ ] **Step 5: Commit**

```bash
git add alfredo/reminders_sync.py tests/test_reminders_sync.py
git commit -m "feat: reminders_sync (two-way reconcile + push actions)"
```

---

### Task 6: Trim the notifier (WhatsApp only "to review")

**Files:**
- Modify: `alfredo/notifier.py` (build_digest: only pending_review + upcoming notices)
- Test: `tests/test_notifier.py` (update tests)

**Interfaces:**
- Consumes: `notifier.build_digest`, `notifier.notify` (from Phase 1).
- Produces: `build_digest` counts `pending_review` + `notice`/`open` items with `due_date` within `DUE_SOON_DAYS`. Actions are NO longer counted (they go to Reminders).

- [ ] **Step 1: Update the existing test and add one — in `tests/test_notifier.py`**

Replace `test_build_digest_counts_review_and_due_soon` with:

```python
def test_build_digest_counts_review_and_due_soon_avisos(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1"), _cand("M2")], [
        Verdict(source_ref="M1", kind="uncertain", status="pending_review",
                title="¿Reunión?", confidence=0.4, agent_question="¿quién?"),
        Verdict(source_ref="M2", kind="notice", status="open",
                title="Acto fin de año", due_date="2026-06-22", confidence=0.9),
    ])
    digest = notifier.build_digest(conn, today="2026-06-21")
    assert "1 para revisar" in digest
    assert "vence" in digest
    assert "Acto fin de año" in digest


def test_build_digest_ignores_open_acciones(tmp_db):
    conn = _setup(tmp_db)
    # An open action with an upcoming date must NOT trigger the digest (it goes to Reminders).
    store.apply_verdicts(conn, [_cand("M1")], [
        Verdict(source_ref="M1", kind="action", status="open",
                title="Pagar algo", due_date="2026-06-22", confidence=0.9)])
    assert notifier.build_digest(conn, today="2026-06-21") is None
```

- [ ] **Step 2: Run and verify it fails**

Run: `.venv/bin/python -m pytest tests/test_notifier.py -k "avisos or ignores" -v`
Expected: FAIL (`test_build_digest_ignores_open_acciones` fails: currently an action with a due_date counts).

- [ ] **Step 3: Implement the change in `alfredo/notifier.py`**

In `build_digest`, replace the `due_rows` query with one that filters `kind='notice'`:

```python
    due_rows = conn.execute(
        """SELECT title, due_date FROM items
           WHERE status='open' AND kind='notice' AND due_date IS NOT NULL
             AND due_date >= ? AND due_date <= ?
           ORDER BY due_date ASC""",
        (today, soon),
    ).fetchall()
```

(The rest of `build_digest` and `notify` stays the same: counts `review` = `pending_review`, and builds the digest if there's anything.)

- [ ] **Step 4: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_notifier.py -v`
Expected: PASS (the notifier tests, with the updated tests).

- [ ] **Step 5: Commit**

```bash
git add alfredo/notifier.py tests/test_notifier.py
git commit -m "feat: WhatsApp notifier only counts uncertain items + upcoming notices"
```

---

### Task 7: Integrate `reminders_sync` into the pipeline

**Files:**
- Modify: `alfredo/cli.py` (`run_pipeline`: + reminders_sync step with error isolation)
- Test: `tests/test_cli.py` (update the end-to-end)

**Interfaces:**
- Consumes: `reminders_sync.sync`, `cli.run_pipeline` (from Phase 1).
- Produces: `run_pipeline` runs `reminders_sync.sync` after `advance_watermarks` (try/except), before `notify`. Returns `{"candidates","items","reminders","notified"}`.

- [ ] **Step 1: Update the end-to-end test — in `tests/test_cli.py`**

Replace the body of the `run` function inside `test_run_pipeline_end_to_end` and add the reminders assertion. The complete new version of the test:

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
    # The classified action was pushed to Reminders.
    assert res["reminders"]["pushed"] >= 1
    assert conn.execute(
        "SELECT count(*) FROM items WHERE reminder_synced_at IS NOT NULL"
    ).fetchone()[0] >= 1
```

- [ ] **Step 2: Run and verify it fails**

Run: `.venv/bin/python -m pytest tests/test_cli.py::test_run_pipeline_end_to_end -v`
Expected: FAIL (`res["reminders"]` doesn't exist).

- [ ] **Step 3: Implement in `alfredo/cli.py`**

Add the import at the top (with the other alfredo imports):

```python
import sys

from alfredo import classifier, collector, db, discovery, notifier, reminders_sync, store
```

(If `import sys` is already there, don't duplicate it; add `reminders_sync` to the alfredo imports line.)

Replace the body of `run_pipeline` with:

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
    except Exception as e:  # don't abort the pipeline if Reminders/TCC fails
        print(f"reminders_sync falló (¿permiso de Recordatorios?): {e}", file=sys.stderr)

    notified = notifier.notify(conn, today=today, run=run) if notify else False
    return {"candidates": len(cands), "items": res["inserted"],
            "reminders": sync_res, "notified": notified}
```

- [ ] **Step 4: Run and verify they pass**

Run: `.venv/bin/python -m pytest tests/test_cli.py -v`
Expected: PASS (including the updated end-to-end).

- [ ] **Step 5: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (all: Phase 1 + Phase 2).

- [ ] **Step 6: Commit**

```bash
git add alfredo/cli.py tests/test_cli.py
git commit -m "feat: integrate reminders_sync into run_pipeline (with error isolation)"
```

---

### Task 8: Closeout — install reminders-cli, validate, cron, merge (MANUAL, with the user)

> This task has **real effects** (installs software, modifies the LaunchAgent, runs the real pipeline that writes to Reminders and sends WhatsApp). **It is not run by a subagent**: it's done interactively with the user. Steps:

- [ ] **Step 1: Install reminders-cli**

Run: `brew install keith/formulae/reminders-cli`
Expected: installs the `reminders` binary. Verify: `reminders --help`.

- [ ] **Step 2: Grant TCC permission (interactive)**

Run: `reminders show-lists`
Expected: macOS asks for permission to access Reminders → grant it. Then it lists the existing lists.

- [ ] **Step 3: Real validation run**

Run: `cd /Users/ramiroaraujo/Development/alfredo && .venv/bin/python -m alfredo run`
Expected: creates the "Alfredo" list, pushes the ~13 open actions with priority. Verify in Reminders.app that they appear with title/date/priority. Verify `reminders_sync` in the output (`pushed` > 0).

- [ ] **Step 4: Validate two-way**

Complete 1 reminder in Reminders.app, delete another. Run again:
Run: `.venv/bin/python -m alfredo run`
Expected: the completed one → item `done`; the deleted one → item `dismissed`. Verify: `.venv/bin/python -m alfredo items --status done` and `--status dismissed`.

- [ ] **Step 5: Cron (Phase 1 Task 12, deferred) — wrapper + LaunchAgent**

Follow Task 12 of the Phase 1 plan (`docs/superpowers/plans/2026-06-21-alfredo-fase1-mvp.md`): create `scripts/alfredo-cron.sh` (sync wacli → `python -m alfredo run`), back up the plist, modify the `ProgramArguments` of the LaunchAgent `com.ramiroaraujo.wacli-sync` to call the wrapper, reload, manual validation trigger. **TCC note:** confirm that the Reminders permission works from the LaunchAgent context (run the wrapper by hand first; if it fails due to TCC, grant permission to the corresponding process).

- [ ] **Step 6: Merge to main**

```bash
cd /Users/ramiroaraujo/Development/alfredo
git checkout main
git merge --no-ff alfredo-fase1-mvp -m "merge: Alfredo Phase 1 (MVP) + Phase 2 (Reminders sync)"
```

---

## Self-Review (author's checklist)

**Spec coverage (2026-06-21-reminders-sync-design.md):**
- §2 scope only `action` → Task 5 push filters `kind='action'`. ✓
- §2 dedicated list "Alfredo" → Task 4 `ensure_list`/`LIST_NAME`. ✓
- §2 two-way (complete→done, delete→dismiss) → Task 5 reconcile. ✓
- §2 reminders-cli tooling → Task 4 wrapper. ✓
- §2 urgency from classifier → Task 2 (+`urgency`) → Task 5 push `--priority`. ✓
- §2 WhatsApp only "to review" → Task 6. ✓
- §3.2 column migration → Task 1. ✓
- §3.3 `[alfredo:<id>]` mapping + external_id backfill → Task 5 (`build_notes`, `_MARKER`, `set_reminder_id`). ✓
- §3.4 reconcile/forward/push → Task 5. ✓
- §3.5 urgency→priority → Task 4 `add_reminder` `--priority` + Task 5 passes `urgency`. ✓
- §3.6 reminder content (notes with marker, due_date+due_time) → Task 4/5. ✓
- §3.7 trimmed notifier → Task 6. ✓
- §4 setup/TCC + §5 error isolation → Task 7 (try/except) + Task 8 (install/permission). ✓
- §6 testing (edge behind run, unit) → each task. ✓
- §8 deferred cron + merge → Task 8. ✓

**Placeholder scan:** no TBD/TODO; code and commands complete. Task 8 is manual by design (real effects), with concrete steps.

**Type consistency:** `Verdict.urgency: str` (Task 2) ↔ `apply_verdicts` persists it (Task 3) ↔ push reads `i.urgency` and passes it as `priority` (Task 5) ↔ `add_reminder(priority=...)` (Task 4). `list_reminders` returns `{external_id,is_completed,notes,title}` (Task 4) ↔ consumed in `sync` (Task 5). `mark_reminder_pushed`/`set_reminder_id` (Task 3) ↔ used in `sync` (Task 5). `run_pipeline` returns `reminders` (Task 7) ↔ end-to-end test assertion (Task 7). Consistent.

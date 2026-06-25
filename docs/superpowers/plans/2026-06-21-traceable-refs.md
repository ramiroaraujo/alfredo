# Traceable references in reminders (Phase 4) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** That every reminder allows tracing the origin — WhatsApp adds the local date+time of the message; email adds a direct link to Gmail (search by Message-ID) in the notes.

**Architecture:** New `source_ts` column in items (persisted on insert, backfillable via wacli). `build_notes` builds the suffix by channel type: WhatsApp → `vía <grupo> · dd/mm HH:MM` (BA time via `zoneinfo`), email → `vía <canal>` + `rfc822msgid:` URL. One-time `alfredo backfill-refs` command reuses the re-sync path (delete+recreate) from Phase 3 to enrich the current reminders.

**Tech Stack:** Python 3.14 stdlib-only at runtime (sqlite3, json, datetime, zoneinfo, urllib.parse), pytest dev-only, `.venv` at the root. External CLIs (`wacli`, `reminders`) behind the injectable `Runner`.

## Global Constraints

- Stdlib-only at runtime; pytest only in dev. Run with `.venv/bin/python -m pytest`.
- NO family PII in versioned files (phone numbers, kids' names, real JIDs/domains). Tests 100% synthetic (`x@g.us`, `colegio.example`, `Grupo X`). The Gmail account index is NOT hardcoded: it comes from the local toml (`gmail_account_index`, default `"0"`).
- `wacli` ALWAYS behind the injectable `run` (testable with fakes). Do not call binaries directly in tested code.
- Conservative/graceful: if `source_ts` is missing or the `source_ref` doesn't look like a Message-ID, the extra data is omitted (it never breaks the note).
- `source_ts` is a new TEXT column → idempotent migration via `db._migrate` (same as `reminder_id`/`urgency`), do NOT rewrite the schema.
- Subagents: stage explicit files in each commit (NEVER `git add -A`).
- WhatsApp timezone: `America/Argentina/Buenos_Aires` via `zoneinfo` (stdlib; macOS ships the system tz database).

---

## File Structure

- **Modify** `alfredo/schema.sql` — add `source_ts TEXT` column to the items CREATE.
- **Modify** `alfredo/db.py` — add `source_ts` to `_ITEM_COLUMNS` (migration).
- **Modify** `alfredo/config.py` — `gmail_account_index()`.
- **Modify** `alfredo/store.py` — `apply_verdicts` persists `source_ts`; new `set_source_ts`, `mark_for_resync`.
- **Modify** `alfredo/reminders_sync.py` — enriched `build_notes` + helpers `_local_hhmm`/`_gmail_url`; push query adds `source_ref`/`source_ts`/`kind`.
- **Modify** `alfredo/sources/whatsapp.py` — `fetch_message_ts` (wacli messages show).
- **Create** `alfredo/backfill.py` — `backfill_refs` (one-time orchestration).
- **Modify** `alfredo/cli.py` — `backfill-refs` command.
- **Modify/Create tests**: `tests/test_db.py`, `tests/test_config.py`, `tests/test_store.py`, `tests/test_reminders_sync.py`, `tests/test_whatsapp_source.py`, `tests/test_backfill.py`, `tests/test_cli.py`.

---

## Task 1: Foundation — `source_ts` schema + migration + `config.gmail_account_index`

**Files:**
- Modify: `alfredo/schema.sql:30`
- Modify: `alfredo/db.py:11-15`
- Modify: `alfredo/config.py`
- Test: `tests/test_db.py`, `tests/test_config.py`

**Interfaces:**
- Produces:
  - `items.source_ts TEXT` column (fresh via schema; old via `_migrate`).
  - `config.gmail_account_index() -> str` — Gmail account index from the local toml (default `"0"`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_db.py`, add:

```python
def test_migrate_adds_source_ts_to_old_db(tmp_db):
    conn = db.connect()
    # "old" items table without the new columns
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, channel_id INTEGER, "
                 "kind TEXT, status TEXT, title TEXT, source_ref TEXT)")
    db._migrate(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "source_ts" in cols
```

In `tests/test_config.py`, add:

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

(`tests/test_db.py` already imports `db`; `tests/test_config.py` already imports what's needed — if not, add `from alfredo import config` at the top.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_db.py::test_migrate_adds_source_ts_to_old_db tests/test_config.py::test_gmail_account_index_default tests/test_config.py::test_gmail_account_index_override -v`
Expected: FAIL (source_ts isn't added; `gmail_account_index` doesn't exist → AttributeError).

- [ ] **Step 3: Add `source_ts` to schema**

In `alfredo/schema.sql`, after the `urgency TEXT,` line (line 30), add:

```sql
  source_ts      TEXT,
```

- [ ] **Step 4: Add `source_ts` to the migration**

In `alfredo/db.py`, extend `_ITEM_COLUMNS`:

```python
_ITEM_COLUMNS = (
    ("reminder_id", "TEXT"),
    ("reminder_synced_at", "TEXT"),
    ("urgency", "TEXT"),
    ("source_ts", "TEXT"),
)
```

- [ ] **Step 5: Add `config.gmail_account_index`**

In `alfredo/config.py`, add at the end:

```python
def gmail_account_index() -> str:
    """Gmail account index for the reminder URLs (.../mail/u/<n>/)."""
    return str(load_local().get("gmail_account_index", "0"))
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_db.py tests/test_config.py -v`
Expected: PASS (new + existing).

- [ ] **Step 7: Commit**

```bash
git add alfredo/schema.sql alfredo/db.py alfredo/config.py tests/test_db.py tests/test_config.py
git commit -m "feat: source_ts column (migration) + config.gmail_account_index"
```

---

## Task 2: store — persist `source_ts` + `set_source_ts` + `mark_for_resync`

**Files:**
- Modify: `alfredo/store.py:21-31` (INSERT of `apply_verdicts`)
- Modify: `alfredo/store.py` (new helpers at the end)
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `items.source_ts` column (Task 1); `Candidate.ts`.
- Produces:
  - `apply_verdicts` now persists `source_ts = cand.ts`.
  - `store.set_source_ts(conn, item_id: int, source_ts: str) -> None`.
  - `store.mark_for_resync(conn, item_id: int) -> None` — `reminder_synced_at=NULL` keeping `reminder_id` (triggers delete+recreate from Phase 3).

- [ ] **Step 1: Write the failing tests**

In `tests/test_store.py`, add (reuses `_setup`/`_cand`):

```python
def test_apply_verdicts_persists_source_ts(tmp_db):
    conn = _setup(tmp_db)
    cands = [_cand("M1", "2026-06-20T10:00:00Z")]
    store.apply_verdicts(conn, cands,
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    row = conn.execute("SELECT source_ts FROM items WHERE source_ref='M1'").fetchone()
    assert row["source_ts"] == "2026-06-20T10:00:00Z"


def test_set_source_ts(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='M1'").fetchone()[0]
    store.set_source_ts(conn, iid, "2026-06-01T01:03:41Z")
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] == "2026-06-01T01:03:41Z"


def test_mark_for_resync_keeps_reminder_id(tmp_db):
    conn = _setup(tmp_db)
    store.apply_verdicts(conn, [_cand("M1", "2026-06-20T10:00:00Z")],
        [Verdict(source_ref="M1", kind="action", status="open", title="T", confidence=0.9)])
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
Expected: FAIL (source_ts isn't persisted; helpers don't exist).

- [ ] **Step 3: Persist `source_ts` in `apply_verdicts`**

In `alfredo/store.py`, replace the INSERT of `apply_verdicts` (lines 21-31) with (adds `source_ts` as the 16th column):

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

In `alfredo/store.py`, add at the end:

```python
def set_source_ts(conn, item_id: int, source_ts: str) -> None:
    conn.execute("UPDATE items SET source_ts=? WHERE id=?", (source_ts, item_id))
    conn.commit()


def mark_for_resync(conn, item_id: int) -> None:
    """Force re-sync of the reminder (synced_at=NULL) keeping reminder_id (delete+recreate)."""
    conn.execute(
        "UPDATE items SET reminder_synced_at=NULL, updated_at=datetime('now') WHERE id=?",
        (item_id,),
    )
    conn.commit()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_store.py -v`
Expected: PASS (new + existing; the existing `apply_verdicts` ones stay green because source_ts is an optional extra column).

- [ ] **Step 6: Commit**

```bash
git add alfredo/store.py tests/test_store.py
git commit -m "feat(store): persist source_ts in apply_verdicts + set_source_ts/mark_for_resync"
```

---

## Task 3: reminders_sync — enriched `build_notes` (WhatsApp time + Gmail link)

**Files:**
- Modify: `alfredo/reminders_sync.py` (imports, helpers, `build_notes`, push query)
- Test: `tests/test_reminders_sync.py`

**Interfaces:**
- Consumes: `config.gmail_account_index` (Task 1); columns `source_ts`/`source_ref`/`channels.kind`.
- Produces:
  - `build_notes(detail, channel_name, item_id, *, kind, source_ts=None, source_ref=None) -> str` (new signature).
  - Helpers `_local_hhmm(source_ts) -> str | None`, `_gmail_url(source_ref) -> str | None`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_reminders_sync.py`, add (import the module at the top: `from alfredo import reminders_sync` is already there):

```python
def test_build_notes_whatsapp_with_ts():
    notes = reminders_sync.build_notes("d", "Grupo X", 5, kind="whatsapp",
                                       source_ts="2026-06-01T01:03:41Z")
    assert "vía Grupo X · 31/05 22:03" in notes   # UTC 01:03 → Buenos Aires (-3) = 31/05 22:03 (BA time)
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
    assert "abc%24def%40colegio.example" in notes   # URL-encoded ($→%24, @→%40)
    assert "[alfredo:9]" in notes


def test_build_notes_email_without_msgid():
    notes = reminders_sync.build_notes("d", "Colegio", 9, kind="email",
                                       source_ref="deadbeef1234")   # no @ → internal id, not a Message-ID
    assert "mail.google.com" not in notes
    assert "vía Colegio" in notes


def test_local_hhmm_invalid_returns_none():
    assert reminders_sync._local_hhmm("") is None
    assert reminders_sync._local_hhmm("no-es-fecha") is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_reminders_sync.py -k "build_notes or local_hhmm" -v`
Expected: FAIL (old `build_notes` signature doesn't accept `kind=`; helpers don't exist).

- [ ] **Step 3: Add imports + helpers**

In `alfredo/reminders_sync.py`, replace the imports block (lines 1-10) with:

```python
"""Two-way sync orchestrator with Mac Reminders."""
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
    """RFC3339 UTC → 'dd/mm HH:MM' in Buenos Aires time. None if missing/unparseable."""
    if not source_ts:
        return None
    try:
        dt = datetime.fromisoformat(source_ts)
    except (TypeError, ValueError):
        return None
    return dt.astimezone(_BA_TZ).strftime("%d/%m %H:%M")


def _gmail_url(source_ref) -> str | None:
    """Gmail link to the exact message (search by Message-ID). None if it doesn't look like a Message-ID."""
    if not source_ref or "@" not in source_ref:
        return None
    n = config.gmail_account_index()
    return f"https://mail.google.com/mail/u/{n}/#search/rfc822msgid:{quote(source_ref, safe='')}"
```

- [ ] **Step 4: Rewrite `build_notes`**

In `alfredo/reminders_sync.py`, replace the `build_notes` function (was lines 13-19) with:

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

In `alfredo/reminders_sync.py`, replace the push loop block (was lines 63-81) with (adds `source_ref`/`source_ts`/`kind` to the SELECT and the call):

```python
    for row in conn.execute(
        "SELECT i.id, i.title, i.detail, i.due_date, i.due_time, i.urgency, "
        "       i.reminder_id, i.source_ref, i.source_ts, "
        "       c.name AS channel, c.kind AS ckind "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.kind='action' AND i.reminder_synced_at IS NULL"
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
Expected: PASS (all: the new ones + the existing Phase 2/3 ones — these don't assert the exact content of the `vía` line, so the extra data doesn't break them).

- [ ] **Step 8: Commit**

```bash
git add alfredo/reminders_sync.py tests/test_reminders_sync.py
git commit -m "feat(reminders_sync): notes with WhatsApp time (BA) and Gmail link by Message-ID"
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

In `tests/test_whatsapp_source.py`, add (the file already imports `json`; if not, add it):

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

Create `tests/test_backfill.py`:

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
        [Verdict(source_ref="MID1", kind="action", status="open", title="T", confidence=0.9)])
    iid = conn.execute("SELECT id FROM items WHERE source_ref='MID1'").fetchone()[0]
    # simulate an old item: already pushed with a live reminder but WITHOUT source_ts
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
    assert any("messages" in c and "show" in c for c in calls)      # queried wacli
    assert any("delete" in c and "E1" in c for c in calls)          # deleted the old reminder
    assert any("add" in c for c in calls)                           # recreated it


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
    assert res["source_ts_filled"] == 0                              # wacli didn't return a ts
    assert conn.execute("SELECT source_ts FROM items WHERE id=?", (iid,)).fetchone()[0] is None
    assert res["resynced"] >= 1                                      # re-syncs anyway, doesn't crash
```

In `tests/test_cli.py`, add:

```python
def test_main_backfill_refs_runs(tmp_db, monkeypatch, capsys):
    conn = db.connect()
    db.init_db(conn)
    monkeypatch.setattr(cli.backfill, "backfill_refs",
                        lambda c, **k: {"source_ts_filled": 2, "resynced": 3})
    assert cli.main(["backfill-refs"]) == 0
    out = capsys.readouterr().out
    assert "source_ts_backfilled=2" in out and "resynced=3" in out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_whatsapp_source.py -k fetch_message_ts tests/test_backfill.py tests/test_cli.py::test_main_backfill_refs_runs -v`
Expected: FAIL (`fetch_message_ts` / `backfill` module / `cli.backfill` don't exist).

- [ ] **Step 3: Add `fetch_message_ts` to the WhatsApp source**

In `alfredo/sources/whatsapp.py`, add at the end (the module already has `import json`, `config`, `run_cmd`, `Runner`):

```python
def fetch_message_ts(chat: str, msg_id: str, *, run: Runner = run_cmd) -> str | None:
    """Fetch the Timestamp (RFC3339) of a message by chat+MsgID via wacli. None if absent."""
    args = [config.WACLI_BIN, "messages", "show",
            "--chat", chat, "--id", msg_id, "--json"]
    payload = json.loads(run(args))
    if not payload.get("success"):
        return None
    return (payload.get("data") or {}).get("Timestamp") or None
```

- [ ] **Step 4: Create `alfredo/backfill.py`**

```python
"""One-time backfill of traceable references (WhatsApp time / email link) in reminders."""
from __future__ import annotations

from alfredo import reminders_sync, store
from alfredo.shell import run_cmd
from alfredo.sources import whatsapp
from alfredo.sources.base import Runner


def backfill_refs(conn, *, run: Runner = run_cmd) -> dict:
    # Pass 1: reconcile to fill in reminder_id for the already-pushed reminders
    # (without this, forcing a re-sync of an item with reminder_id NULL would create a duplicate).
    reminders_sync.sync(conn, run=run)

    # WhatsApp: recover the missing source_ts of open items via wacli.
    filled = 0
    rows = conn.execute(
        "SELECT i.id, i.source_ref, c.ext_id FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE c.kind='whatsapp' AND i.status='open' AND i.kind='action' AND i.source_ts IS NULL"
    ).fetchall()
    for row in rows:
        try:
            ts = whatsapp.fetch_message_ts(row["ext_id"], row["source_ref"], run=run)
        except Exception:
            ts = None
        if ts:
            store.set_source_ts(conn, row["id"], ts)
            filled += 1

    # Force re-sync of items with a live reminder (reminder_id present → delete+recreate).
    resynced = 0
    for row in conn.execute(
        "SELECT id FROM items WHERE status='open' AND kind='action' AND reminder_id IS NOT NULL"
    ).fetchall():
        store.mark_for_resync(conn, row["id"])
        resynced += 1

    # Pass 2: re-push (deletes the old reminder + recreates it with enriched notes).
    reminders_sync.sync(conn, run=run)
    return {"source_ts_filled": filled, "resynced": resynced}
```

- [ ] **Step 5: Wire the CLI command**

In `alfredo/cli.py`, change the import line (line 8) to include `backfill`:

```python
from alfredo import backfill, classifier, collector, db, deduper, discovery, notifier, reminders_sync, store
```

Add the function (after `_cmd_dedupe`):

```python
def _cmd_backfill_refs(args) -> int:
    conn = db.connect()
    db.init_db(conn)
    try:
        res = backfill.backfill_refs(conn)
    except Exception as e:
        print(f"backfill-refs failed: {e}", file=sys.stderr)
        return 1
    print(f"source_ts_backfilled={res['source_ts_filled']} "
          f"resynced={res['resynced']}")
    return 0
```

Register the subparser in `main` (after the `pdd` block of `dedupe`):

```python
    pbr = sub.add_parser("backfill-refs",
                         help="one-time backfill of refs (WhatsApp time / email link)")
    pbr.set_defaults(func=_cmd_backfill_refs)
```

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS (all: the new Phase 4 ones + the existing ones).

- [ ] **Step 7: Commit**

```bash
git add alfredo/sources/whatsapp.py alfredo/backfill.py alfredo/cli.py tests/test_whatsapp_source.py tests/test_backfill.py tests/test_cli.py
git commit -m "feat: backfill-refs command (recovers WhatsApp ts via wacli + enriched re-sync)"
```

---

## Self-Review

**1. Spec coverage** (`docs/superpowers/specs/2026-06-21-traceable-refs-design.md`):

| Spec | Task |
|------|------|
| §3.1 `source_ts` column + migration | Task 1 |
| §3.6 `config.gmail_account_index` | Task 1 |
| §3.2 `apply_verdicts` persists source_ts; `set_source_ts`, `mark_for_resync` | Task 2 |
| §3.3 `build_notes` (signature + WhatsApp/email) + push query | Task 3 |
| §3.5 BA timezone (`_local_hhmm`) | Task 3 |
| §3.4 Gmail `rfc822msgid` URL (`_gmail_url`, encode, omission without `@`) | Task 3 |
| §3.7 backfill (pass1 reconcile → wacli ts → mark_for_resync only with reminder_id → pass2) | Task 4 |
| §3.7 `wacli messages show` | Task 4 (`whatsapp.fetch_message_ts`) |
| §3.8 CLI `backfill-refs` | Task 4 |
| §5 testing (notes, helpers, persistence, backfill, wacli isolation, regression) | Tasks 1-4 |

No gaps.

**2. Placeholder scan:** no TODO/TBD; all code complete and inline.

**3. Type consistency:** `build_notes(detail, channel_name, item_id, *, kind, source_ts=None, source_ref=None)` — defined in Task 3, used by the push of the same task. `_local_hhmm`/`_gmail_url` defined and used in Task 3. `set_source_ts(conn, item_id, source_ts)`, `mark_for_resync(conn, item_id)` (Task 2) used by `backfill_refs` (Task 4). `fetch_message_ts(chat, msg_id, *, run)` (Task 4) used by `backfill_refs`. `config.gmail_account_index() -> str` (Task 1) used by `_gmail_url` (Task 3). `backfill.backfill_refs(conn, *, run)` (Task 4) used by the CLI. Consistent signatures.

**Migration note:** `source_ts` is optional TEXT → `db._migrate` adds it to old DBs; no schema rewrite. The backfill makes two passes of `reminders_sync.sync` (reconcile first so reminders aren't duplicated).

**Closeout (post-merge, manual):** run `alfredo backfill-refs` once to enrich the current reminders (recovers the time of the old WhatsApp messages via wacli and rebuilds the email links).

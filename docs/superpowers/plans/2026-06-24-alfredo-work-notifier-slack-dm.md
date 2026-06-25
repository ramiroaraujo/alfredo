# Work Notifier (Slack self-DM, reaction-to-done) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Post open work items into Ramiro's Slack self-DM, one clickable message per item, and let ✅/❌ reactions drive completion (done/dismissed), reusing the existing work-run cadence.

**Architecture:** A new `alfredo/work/notifier.py` orchestrates three passes per run — reconcile reactions → annotate CLI-closed messages → post new items — over the work DB. All Slack I/O goes through four new injectable helpers in `alfredo/sources/slack.py`. Item↔message identity lives in three new work-only columns (`dm_channel`, `dm_ts`, `dm_closed_at`). The pass is wired into `run_work_pipeline` behind a guarded `try/except`, controlled by the existing `--no-notify` flag.

**Tech Stack:** Python 3.14, stdlib only (`urllib`, `sqlite3`, `zoneinfo`), pytest. Slack Web API over the existing user xoxp token. Run tests with `.venv/bin/python -m pytest` (never bare `python`).

## Global Constraints

- **Token from env only.** The Slack token is read from `SLACK_BOT_TOKEN` (`config.SLACK_TOKEN_ENV`). It is NEVER written to the repo, a toml, the DB, or logs.
- **Tests 100% synthetic.** No real Slack ids, workspace, emails, channel names, or tokens. Use `U_TEST`, `C9`, `D1`, `t`, etc. HTTP is always the injectable fake — tests never touch the network.
- **Work DB only.** All schema/store changes target the work flow. The personal `alfredo/notifier.py` and `alfredo/reminders_sync.py` are NOT modified.
- **Reaction vocabulary:** ✅ = `white_check_mark` → `done`; ❌ = `x` → `dismissed`. ✅ wins if both present. Only reactions whose `users` list contains `config.work_slack_user_id()` count.
- **Scope of what posts:** `status='open'` items of kind `accion`, `seguimiento`, or `dudoso`.
- **Message format (exact):**
  ```
  {emoji} [{kind}] {title}
  {detail}                      ← line omitted when detail is empty
  vía {channel} · {dd/mm HH:MM} ← time omitted when source_ts is naive/absent
  🔗 {permalink}                ← line omitted when no link can be built
  ```
  Emoji by kind: `accion`→📋, `dudoso`→🔎, `seguimiento`→↩️, fallback→📌. Time is `source_ts` rendered in `America/Argentina/Buenos_Aires`.
- **Every commit ends with these two trailers** (verbatim):
  ```
  Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Tgmtd844yMF57uEurkDdW5
  ```
- **Branch:** work on `alfredo-work-track` (already checked out). Do not touch `main`.

---

## File Structure

- `alfredo/sources/slack.py` — **modify**: add `resolve_self_dm`, `post_message`, `get_reactions`, `update_message` (thin injectable Web API wrappers, same shape as the existing `get_permalink`).
- `alfredo/config.py` — **modify**: extend `WORK_ITEM_COLUMNS` with the three `dm_*` columns.
- `alfredo/store.py` — **modify**: add the DM write/query helpers (`mark_dm_posted`, `mark_dm_closed`, `set_ext_url`, `items_to_post`, `items_awaiting_reaction`, `items_to_annotate_closed`).
- `alfredo/work/notifier.py` — **create**: the notifier (message build, three passes, `notify_work` orchestration).
- `alfredo/work/pipeline.py` — **modify**: guarded notifier pass + `notify` param + `notify` result key.
- `alfredo/cli.py` — **modify**: `_cmd_work_run` passes `notify=not args.no_notify`, prints notifier counts; update `--no-notify` help text.
- `tests/test_slack_source.py` — **modify**: helper tests (Task 1).
- `tests/test_work_store_dm.py` — **create**: store/schema tests (Task 2).
- `tests/test_work_notifier.py` — **create**: notifier tests (Task 3).
- `tests/test_work_pipeline.py` — **modify**: pipeline wiring tests (Task 4).
- `tests/test_work_cli.py` — **modify**: CLI flag test (Task 4).

---

## Task 1: Slack DM Web API helpers

**Files:**
- Modify: `alfredo/sources/slack.py` (append after `get_permalink`, end of file)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Consumes: existing `slack.slack_call`, `slack._http`, `slack.SlackError`, and the test helper `fake_http` (already in `tests/test_slack_source.py`).
- Produces:
  - `resolve_self_dm(*, user_id: str, token, http=_http) -> str` — DM channel id from `conversations.open`.
  - `post_message(channel: str, text: str, *, token, http=_http) -> str` — posts via `chat.postMessage`, returns the message `ts`.
  - `get_reactions(channel: str, ts: str, *, token, http=_http) -> list[dict]` — reactions list (`[{name, users, count}]`) from `reactions.get`, `[]` if none.
  - `update_message(channel: str, ts: str, text: str, *, token, http=_http) -> None` — edits via `chat.update`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_slack_source.py`:

```python
def test_resolve_self_dm_returns_channel_id():
    http = fake_http({"conversations.open": {"ok": True, "channel": {"id": "D1"}}})
    assert slack.resolve_self_dm(user_id="U_TEST", token="t", http=http) == "D1"
    assert http.calls[0] == ("conversations.open", {"users": "U_TEST"}, "t")


def test_post_message_returns_ts_and_disables_unfurl():
    http = fake_http({"chat.postMessage": {"ok": True, "ts": "111.222"}})
    ts = slack.post_message("D1", "hello", token="t", http=http)
    assert ts == "111.222"
    method, params, _ = http.calls[0]
    assert method == "chat.postMessage"
    assert params["channel"] == "D1" and params["text"] == "hello"
    assert params["unfurl_links"] == "false" and params["unfurl_media"] == "false"


def test_get_reactions_parses_list():
    http = fake_http({"reactions.get": {"ok": True, "type": "message",
        "message": {"reactions": [{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}]}}})
    out = slack.get_reactions("D1", "111.222", token="t", http=http)
    assert out == [{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}]


def test_get_reactions_empty_when_no_reactions_key():
    http = fake_http({"reactions.get": {"ok": True, "type": "message", "message": {}}})
    assert slack.get_reactions("D1", "111.222", token="t", http=http) == []


def test_update_message_sends_payload():
    http = fake_http({"chat.update": {"ok": True, "ts": "111.222"}})
    slack.update_message("D1", "111.222", "~done~", token="t", http=http)
    assert http.calls[0] == ("chat.update", {"channel": "D1", "ts": "111.222", "text": "~done~"}, "t")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -k "resolve_self_dm or post_message or get_reactions or update_message" -v`
Expected: FAIL with `AttributeError: module 'alfredo.sources.slack' has no attribute 'resolve_self_dm'`.

- [ ] **Step 3: Implement the helpers**

Append to `alfredo/sources/slack.py`:

```python
def resolve_self_dm(*, user_id: str, token, http=_http) -> str:
    """Channel id de la DM con uno mismo ('mensajes para mí') vía conversations.open."""
    data = slack_call("conversations.open", {"users": user_id}, token=token, http=http)
    return data["channel"]["id"]


def post_message(channel: str, text: str, *, token, http=_http) -> str:
    """Postea un mensaje (chat.postMessage) y devuelve su ts. Sin unfurl para mensajes compactos."""
    data = slack_call("chat.postMessage",
                      {"channel": channel, "text": text,
                       "unfurl_links": "false", "unfurl_media": "false"},
                      token=token, http=http)
    return data["ts"]


def get_reactions(channel: str, ts: str, *, token, http=_http) -> list[dict]:
    """Reacciones de un mensaje (reactions.get). [] si no tiene ninguna."""
    data = slack_call("reactions.get", {"channel": channel, "timestamp": ts, "full": "true"},
                      token=token, http=http)
    return (data.get("message") or {}).get("reactions") or []


def update_message(channel: str, ts: str, text: str, *, token, http=_http) -> None:
    """Edita un mensaje propio (chat.update) — usado para tachar items cerrados."""
    slack_call("chat.update", {"channel": channel, "ts": ts, "text": text},
               token=token, http=http)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -k "resolve_self_dm or post_message or get_reactions or update_message" -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit   # subject: feat(slack): self-DM helpers (open/post/reactions/update) + trailers
```

---

## Task 2: DM identity columns + store helpers

**Files:**
- Modify: `alfredo/config.py:72` (the `WORK_ITEM_COLUMNS` tuple)
- Modify: `alfredo/store.py` (append helpers)
- Test: `tests/test_work_store_dm.py` (create)

**Interfaces:**
- Consumes: `db._migrate` (runs `WORK_ITEM_COLUMNS` via `work_conn()`), existing `store.mark_item`.
- Produces (all commit internally):
  - `store.mark_dm_posted(conn, item_id: int, *, channel: str, ts: str) -> None`
  - `store.mark_dm_closed(conn, item_id: int) -> None`
  - `store.set_ext_url(conn, item_id: int, url: str) -> None`
  - `store.items_to_post(conn) -> list[Row]` — cols: `id, kind, title, detail, source_ref, source_ts, ext_url, channel`
  - `store.items_awaiting_reaction(conn) -> list[Row]` — cols: `id, dm_channel, dm_ts`
  - `store.items_to_annotate_closed(conn) -> list[Row]` — cols: `id, status, title, dm_channel, dm_ts`
- New columns on the work `items` table: `dm_channel TEXT`, `dm_ts TEXT`, `dm_closed_at TEXT`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_work_store_dm.py`:

```python
from alfredo import db, store
from alfredo.work.context import work_conn


def _channel(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="C9", name="#eng", tier="core")


def _item(conn, ch, *, kind="accion", status="open", title="t", ref="C9:1.0",
          detail=None, source_ts=None):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, detail, source_ref, source_ts) "
        "VALUES (?,?,?,?,?,?,?)", (ch, kind, status, title, detail, ref, source_ts))
    conn.commit()
    return cur.lastrowid


def test_migration_adds_dm_columns(work_db):
    conn = work_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert {"dm_channel", "dm_ts", "dm_closed_at"} <= cols


def test_mark_dm_posted_and_awaiting(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch)
    assert store.items_awaiting_reaction(conn) == []          # not posted yet
    store.mark_dm_posted(conn, iid, channel="D1", ts="111.222")
    rows = store.items_awaiting_reaction(conn)
    assert len(rows) == 1 and rows[0]["dm_channel"] == "D1" and rows[0]["dm_ts"] == "111.222"


def test_items_to_post_filters(work_db):
    conn = work_conn()
    ch = _channel(conn)
    keep = _item(conn, ch, kind="accion", ref="C9:1")
    _item(conn, ch, kind="dudoso", ref="C9:2")                # included
    _item(conn, ch, kind="seguimiento", ref="C9:3")           # included
    _item(conn, ch, kind="aviso", ref="C9:4")                 # excluded (kind)
    _item(conn, ch, kind="accion", status="done", ref="C9:5") # excluded (closed)
    posted = _item(conn, ch, kind="accion", ref="C9:6")
    store.mark_dm_posted(conn, posted, channel="D1", ts="9.9") # excluded (already posted)
    ids = [r["id"] for r in store.items_to_post(conn)]
    assert keep in ids and len(ids) == 3


def test_set_ext_url(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch)
    store.set_ext_url(conn, iid, "https://x/p1")
    assert conn.execute("SELECT ext_url FROM items WHERE id=?", (iid,)).fetchone()[0] == "https://x/p1"


def test_annotate_closed_lifecycle(work_db):
    conn = work_conn()
    ch = _channel(conn)
    iid = _item(conn, ch, status="done")
    store.mark_dm_posted(conn, iid, channel="D1", ts="111.222")
    rows = store.items_to_annotate_closed(conn)
    assert len(rows) == 1 and rows[0]["status"] == "done"
    store.mark_dm_closed(conn, iid)
    assert store.items_to_annotate_closed(conn) == []         # already annotated
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_store_dm.py -v`
Expected: FAIL — `test_migration_adds_dm_columns` fails the subset assertion and the others raise `AttributeError: module 'alfredo.store' has no attribute 'mark_dm_posted'`.

- [ ] **Step 3: Extend `WORK_ITEM_COLUMNS`**

In `alfredo/config.py`, replace the `WORK_ITEM_COLUMNS` line:

```python
WORK_ITEM_COLUMNS = (("ext_status", "TEXT"), ("ext_url", "TEXT"),
                     ("dm_channel", "TEXT"), ("dm_ts", "TEXT"), ("dm_closed_at", "TEXT"))
```

- [ ] **Step 4: Add the store helpers**

Append to `alfredo/store.py`:

```python
def mark_dm_posted(conn, item_id: int, *, channel: str, ts: str) -> None:
    conn.execute("UPDATE items SET dm_channel=?, dm_ts=? WHERE id=?", (channel, ts, item_id))
    conn.commit()


def mark_dm_closed(conn, item_id: int) -> None:
    conn.execute("UPDATE items SET dm_closed_at=datetime('now') WHERE id=?", (item_id,))
    conn.commit()


def set_ext_url(conn, item_id: int, url: str) -> None:
    conn.execute("UPDATE items SET ext_url=? WHERE id=?", (url, item_id))
    conn.commit()


def items_to_post(conn):
    """Items abiertos aún no posteados a la self-DM (accion/seguimiento/dudoso)."""
    return conn.execute(
        "SELECT i.id, i.kind, i.title, i.detail, i.source_ref, i.source_ts, i.ext_url, "
        "       c.name AS channel "
        "FROM items i JOIN channels c ON c.id = i.channel_id "
        "WHERE i.status='open' AND i.dm_ts IS NULL "
        "  AND i.kind IN ('accion','seguimiento','dudoso') "
        "ORDER BY i.id").fetchall()


def items_awaiting_reaction(conn):
    """Items abiertos ya posteados: candidatos a reconciliar por reacción."""
    return conn.execute(
        "SELECT id, dm_channel, dm_ts FROM items "
        "WHERE status='open' AND dm_ts IS NOT NULL").fetchall()


def items_to_annotate_closed(conn):
    """Items cerrados por CLI/reacción cuyo mensaje aún no fue tachado."""
    return conn.execute(
        "SELECT id, status, title, dm_channel, dm_ts FROM items "
        "WHERE status IN ('done','dismissed','merged') "
        "  AND dm_ts IS NOT NULL AND dm_closed_at IS NULL").fetchall()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_store_dm.py -v`
Expected: PASS (6 tests).

- [ ] **Step 6: Commit**

```bash
git add alfredo/config.py alfredo/store.py tests/test_work_store_dm.py
git commit   # subject: feat(work): dm_* identity columns + DM store helpers + trailers
```

---

## Task 3: Notifier module

**Files:**
- Create: `alfredo/work/notifier.py`
- Test: `tests/test_work_notifier.py` (create)

**Interfaces:**
- Consumes: Task 1 (`slack.resolve_self_dm/post_message/get_reactions/update_message/get_permalink/SlackError`), Task 2 (`store.items_to_post/items_awaiting_reaction/items_to_annotate_closed/mark_dm_posted/mark_dm_closed/set_ext_url`, `store.mark_item`), `config.work_slack_user_id`, `config.SLACK_TOKEN_ENV`.
- Produces:
  - `notify_work(conn, *, token=None, http=slack._http) -> dict` returning `{"posted": int, "done": int, "dismissed": int, "annotated": int}`.
  - Module constants `WHITE_CHECK = "white_check_mark"`, `X_MARK = "x"`.
  - Internal helpers (tested directly): `_build_text(row, *, permalink)`, `_local_hhmm(source_ts)`, `_ensure_permalink(conn, row, *, token, http)`, `reconcile_reactions(conn, *, token, http, self_id)`, `annotate_closed(conn, *, token, http)`, `post_new(conn, dm, *, token, http, self_id)`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_work_notifier.py`:

```python
from alfredo import db, store
from alfredo.sources import slack
from alfredo.work import notifier
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def _ch(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="C9", name="#eng", tier="core")


def _item(conn, ch, *, kind="accion", status="open", title="Reply Ana", ref="C9:1.0",
          detail=None, source_ts=None, ext_url=None):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, detail, source_ref, source_ts, ext_url) "
        "VALUES (?,?,?,?,?,?,?,?)", (ch, kind, status, title, detail, ref, source_ts, ext_url))
    conn.commit()
    return cur.lastrowid


# --- message format ---

def test_build_text_full():
    row = {"kind": "accion", "title": "Reply Ana", "detail": "re: budget",
           "source_ts": "2024-06-20T14:32:00Z", "channel": "#eng"}
    out = notifier._build_text(row, permalink="https://x/p1")
    assert out.startswith("📋 [accion] Reply Ana")
    assert "re: budget" in out
    assert "vía #eng · " in out
    assert out.endswith("🔗 https://x/p1")


def test_build_text_omits_detail_time_link():
    row = {"kind": "dudoso", "title": "Maybe?", "detail": None,
           "source_ts": None, "channel": "#eng"}
    out = notifier._build_text(row, permalink=None)
    assert out == "🔎 [dudoso] Maybe?\nvía #eng"


def test_local_hhmm_naive_returns_none():
    assert notifier._local_hhmm("2024-06-20") is None       # date-only / naive → no fake time
    assert notifier._local_hhmm(None) is None


# --- permalink resolution ---

def test_ensure_permalink_reuses_ext_url(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ext_url="https://x/pre")
    row = store.items_to_post(conn)[0]
    http = fake_http({})  # must NOT be called
    assert notifier._ensure_permalink(conn, row, token="t", http=http) == "https://x/pre"
    assert http.calls == []


def test_ensure_permalink_builds_and_caches(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ref="C9:1718900000.000100")
    row = store.items_to_post(conn)[0]
    http = fake_http({"chat.getPermalink": {"ok": True, "permalink": "https://x/built"}})
    url = notifier._ensure_permalink(conn, row, token="t", http=http)
    assert url == "https://x/built"
    assert http.calls[0][1] == {"channel": "C9", "message_ts": "1718900000.000100"}
    assert conn.execute("SELECT ext_url FROM items WHERE id=?", (iid,)).fetchone()[0] == "https://x/built"


# --- reconcile reactions ---

def _reactions_http(reactions):
    return fake_http({"reactions.get": {"ok": True, "type": "message",
                                        "message": {"reactions": reactions}}})


def test_reconcile_check_marks_done(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "white_check_mark", "users": ["U_TEST"], "count": 1}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (1, 0)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "done"


def test_reconcile_x_marks_dismissed(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "x", "users": ["U_TEST"], "count": 1}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (0, 1)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "dismissed"


def test_reconcile_check_beats_x(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "x", "users": ["U_TEST"]},
                            {"name": "white_check_mark", "users": ["U_TEST"]}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (1, 0)


def test_reconcile_ignores_other_user_and_none(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = _reactions_http([{"name": "white_check_mark", "users": ["U_SOMEONE_ELSE"]}])
    done, dismissed = notifier.reconcile_reactions(conn, token="t", http=http, self_id="U_TEST")
    assert (done, dismissed) == (0, 0)
    assert conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()[0] == "open"


# --- annotate closed ---

def test_annotate_closed_updates_once(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, status="done", title="Reply Ana")
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")
    http = fake_http({"chat.update": {"ok": True, "ts": "9.9"}})
    assert notifier.annotate_closed(conn, token="t", http=http) == 1
    assert "~Reply Ana~" in http.calls[0][1]["text"]
    assert http.calls[0][1]["text"].startswith("✅")
    assert notifier.annotate_closed(conn, token="t", http=http) == 0   # already annotated, no 2nd call
    assert len(http.calls) == 1


# --- post new ---

def test_post_new_posts_once_and_marks(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch, ext_url="https://x/p1")
    http = fake_http({"chat.postMessage": {"ok": True, "ts": "555.0"}})
    assert notifier.post_new(conn, "D1", token="t", http=http, self_id="U_TEST") == 1
    row = conn.execute("SELECT dm_channel, dm_ts FROM items WHERE id=?", (iid,)).fetchone()
    assert row["dm_channel"] == "D1" and row["dm_ts"] == "555.0"
    assert notifier.post_new(conn, "D1", token="t", http=http, self_id="U_TEST") == 0  # nothing left


# --- orchestration ---

def test_notify_work_end_to_end(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch, ext_url="https://x/p1")
    http = fake_http({
        "conversations.open": {"ok": True, "channel": {"id": "D1"}},
        "chat.postMessage": {"ok": True, "ts": "555.0"},
    })
    res = notifier.notify_work(conn, token="t", http=http)
    assert res == {"posted": 1, "done": 0, "dismissed": 0, "annotated": 0}


def test_notify_work_survives_resolve_failure(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    store.mark_dm_posted(conn, iid, channel="D1", ts="9.9")  # already-posted open item to reconcile
    http = fake_http({
        "reactions.get": {"ok": True, "type": "message",
                          "message": {"reactions": [{"name": "white_check_mark", "users": ["U_TEST"]}]}},
        "chat.update": {"ok": True, "ts": "9.9"},                        # reconcile→done then gets annotated
        "conversations.open": {"ok": False, "error": "user_not_found"},  # posting will fail
    })
    res = notifier.notify_work(conn, token="t", http=http)
    assert res["done"] == 1 and res["posted"] == 0   # reconcile counted; posting skipped, no crash
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_notifier.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.work.notifier'`.

- [ ] **Step 3: Implement the notifier**

Create `alfredo/work/notifier.py`:

```python
"""Work notifier: postea items abiertos a la self-DM de Slack y reconcilia por reacción.
✅ (white_check_mark) → done; ❌ (x) → dismissed. Sin servidor: lee reactions.get en cada corrida."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from alfredo import config, store
from alfredo.sources import slack

WHITE_CHECK = "white_check_mark"   # ✅ → done
X_MARK = "x"                       # ❌ → dismissed

_EMOJI = {"accion": "📋", "dudoso": "🔎", "seguimiento": "↩️"}
_CLOSE_MARK = {"done": "✅", "dismissed": "✖️", "merged": "✖️"}
_BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _local_hhmm(source_ts) -> str | None:
    """RFC3339 con tz → 'dd/mm HH:MM' en hora de Buenos Aires. None si naive/ausente."""
    if not source_ts:
        return None
    try:
        dt = datetime.fromisoformat(source_ts)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(_BA_TZ).strftime("%d/%m %H:%M")


def _build_text(row, *, permalink) -> str:
    emoji = _EMOJI.get(row["kind"], "📌")
    lines = [f"{emoji} [{row['kind']}] {row['title']}"]
    if row["detail"]:
        lines.append(row["detail"])
    hhmm = _local_hhmm(row["source_ts"])
    lines.append(f"vía {row['channel']} · {hhmm}" if hhmm else f"vía {row['channel']}")
    if permalink:
        lines.append(f"🔗 {permalink}")
    return "\n".join(lines)


def _ensure_permalink(conn, row, *, token, http) -> str | None:
    """ext_url si existe (seguimiento); si no, lo construye desde source_ref ('chan:ts') y lo cachea."""
    if row["ext_url"]:
        return row["ext_url"]
    ref = row["source_ref"] or ""
    channel, _, ts = ref.rpartition(":")
    if not channel or not ts:
        return None
    try:
        url = slack.get_permalink(channel, ts, token=token, http=http)
    except slack.SlackError:
        return None
    store.set_ext_url(conn, row["id"], url)
    return url


def reconcile_reactions(conn, *, token, http, self_id) -> tuple[int, int]:
    done = dismissed = 0
    for row in store.items_awaiting_reaction(conn):
        try:
            reactions = slack.get_reactions(row["dm_channel"], row["dm_ts"], token=token, http=http)
        except slack.SlackError as e:
            print(f"notifier: reactions.get falló item #{row['id']}: {e}", file=sys.stderr)
            continue
        names = {r.get("name") for r in reactions if self_id in (r.get("users") or [])}
        if WHITE_CHECK in names:
            store.mark_item(conn, row["id"], "done"); done += 1
        elif X_MARK in names:
            store.mark_item(conn, row["id"], "dismissed"); dismissed += 1
    return done, dismissed


def annotate_closed(conn, *, token, http) -> int:
    n = 0
    for row in store.items_to_annotate_closed(conn):
        mark = _CLOSE_MARK.get(row["status"], "✖️")
        try:
            slack.update_message(row["dm_channel"], row["dm_ts"], f"{mark} ~{row['title']}~",
                                 token=token, http=http)
        except slack.SlackError as e:
            print(f"notifier: chat.update falló item #{row['id']}: {e}", file=sys.stderr)
            continue
        store.mark_dm_closed(conn, row["id"])
        n += 1
    return n


def post_new(conn, dm, *, token, http, self_id) -> int:
    n = 0
    for row in store.items_to_post(conn):
        permalink = _ensure_permalink(conn, row, token=token, http=http)
        try:
            ts = slack.post_message(dm, _build_text(row, permalink=permalink), token=token, http=http)
        except slack.SlackError as e:
            print(f"notifier: chat.postMessage falló item #{row['id']}: {e}", file=sys.stderr)
            continue
        store.mark_dm_posted(conn, row["id"], channel=dm, ts=ts)
        n += 1
    return n


def notify_work(conn, *, token=None, http=slack._http) -> dict:
    token = token or os.environ[config.SLACK_TOKEN_ENV]
    self_id = config.work_slack_user_id()
    done, dismissed = reconcile_reactions(conn, token=token, http=http, self_id=self_id)
    annotated = annotate_closed(conn, token=token, http=http)
    posted = 0
    try:
        dm = slack.resolve_self_dm(user_id=self_id, token=token, http=http)
        posted = post_new(conn, dm, token=token, http=http, self_id=self_id)
    except slack.SlackError as e:   # no pude resolver/postear → reconcile/annotate ya quedaron firmes
        print(f"notifier: posting omitido ({e})", file=sys.stderr)
    return {"posted": posted, "done": done, "dismissed": dismissed, "annotated": annotated}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_notifier.py -v`
Expected: PASS (14 tests).

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/notifier.py tests/test_work_notifier.py
git commit   # subject: feat(work): Slack self-DM notifier (post + reaction reconcile + annotate) + trailers
```

---

## Task 4: Pipeline + CLI wiring

**Files:**
- Modify: `alfredo/work/pipeline.py:15-54`
- Modify: `alfredo/cli.py:154-160` (`_cmd_work_run`) and `:225-226` (the `--no-notify` help)
- Test: `tests/test_work_pipeline.py` (append), `tests/test_work_cli.py` (append)

**Interfaces:**
- Consumes: Task 3 `notifier.notify_work(conn, *, token, http) -> dict`.
- Produces: `run_work_pipeline(..., notify: bool = True)`; result dict gains `"notify"` (the `notify_work` dict). `_cmd_work_run` prints `posteados=… hechos=… descartados=…`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_work_pipeline.py`:

```python
def test_pipeline_runs_notifier_pass(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    calls = {}
    def fake_notify(conn, *, token=None, http=None):
        calls["ran"] = True
        return {"posted": 2, "done": 1, "dismissed": 0, "annotated": 0}
    monkeypatch.setattr(wp.work_notifier, "notify_work", fake_notify)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert calls.get("ran") and res["notify"]["posted"] == 2


def test_pipeline_notify_false_skips(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    def boom(*a, **k):
        raise AssertionError("notifier must not run when notify=False")
    monkeypatch.setattr(wp.work_notifier, "notify_work", boom)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]",
                               now=None, notify=False)
    assert res["notify"] == {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}


def test_pipeline_swallows_notifier_error(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    def boom(conn, *, token=None, http=None):
        raise RuntimeError("slack down")
    monkeypatch.setattr(wp.work_notifier, "notify_work", boom)
    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["notify"] == {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}  # error → defaults
```

Append to `tests/test_work_cli.py`:

```python
def test_work_run_no_notify_passes_flag(work_db, monkeypatch):
    from alfredo import cli

    seen = {}
    def fake_pipeline(conn, **kw):
        seen.update(kw)
        return {"candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0,
                "followups_closed": 0, "notify": {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}}
    monkeypatch.setattr(cli, "_run_work_pipeline", fake_pipeline)
    assert cli.main(["work", "run", "--no-notify"]) == 0
    assert seen["notify"] is False

    seen.clear()
    assert cli.main(["work", "run"]) == 0
    assert seen["notify"] is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py -k notifier tests/test_work_cli.py -k no_notify -v`
Expected: FAIL — `AttributeError: module 'alfredo.work.pipeline' has no attribute 'work_notifier'` and the CLI test sees `notify` absent from `seen`.

- [ ] **Step 3: Wire the pipeline**

In `alfredo/work/pipeline.py`, add the import near the other work imports (after line 11):

```python
from alfredo.work import notifier as work_notifier
```

Change the signature (line 15-16) to add `notify`:

```python
def run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None,
                      broad: bool = False, notify: bool = True) -> dict:
```

Replace the `return {...}` block (lines 52-54) with the notifier pass + extended return:

```python
    # --- notifier pass: postea items a la self-DM y reconcilia reacciones ---
    notify_res = {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}
    if notify:
        try:
            notify_res = work_notifier.notify_work(conn, token=token, http=http)
        except Exception as e:   # un fallo de red no debe tirar abajo la corrida
            print(f"notifier pass falló: {e}", file=sys.stderr)

    return {"candidates": len(cands), "items": res["inserted"],
            "new_by_kind": res.get("new_by_kind"),
            "followups": fopen, "followups_closed": fclosed, "notify": notify_res}
```

- [ ] **Step 4: Wire the CLI**

In `alfredo/cli.py`, replace the body of `_cmd_work_run` (lines 154-159):

```python
def _cmd_work_run(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    res = _run_work_pipeline(conn, broad=args.broad, notify=not args.no_notify)
    n = res.get("notify") or {}
    print(f"candidatos={res['candidates']} items_nuevos={res['items']} "
          f"seguimientos={res['followups']} cerrados={res['followups_closed']} "
          f"posteados={n.get('posted', 0)} hechos={n.get('done', 0)} "
          f"descartados={n.get('dismissed', 0)}")
    return 0
```

Update the `--no-notify` help (line 225-226) to reflect real behavior:

```python
    pwr.add_argument("--no-notify", action="store_true",
                     help="no postear a la self-DM ni reconciliar reacciones")
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py tests/test_work_cli.py -v`
Expected: PASS (existing pipeline/CLI tests + the 4 new ones).

- [ ] **Step 6: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS — all tests green (prior 193 + the new tests).

- [ ] **Step 7: Commit**

```bash
git add alfredo/work/pipeline.py alfredo/cli.py tests/test_work_pipeline.py tests/test_work_cli.py
git commit   # subject: feat(work): wire notifier pass into work-run + --no-notify + trailers
```

---

## Notes for the implementer

- **`_http` is GET-based** (`urllib` + urlencoded query). All four new helpers pass plain-string params (including `"false"`/`"true"`), so they encode cleanly — do not pass Python bools.
- **`fake_http` returns one response per method** regardless of call count or params. Tests that depend on a distinct return value per call use a single item / single call (that is why post/reconcile tests are single-item). Do not refactor `fake_http`.
- **Self-reactions are real:** in Slack you can react to your own messages, and `reactions.get` reports them — the model holds even though the surface is a self-DM.
- **Order in `notify_work` matters:** reconcile (close just-reacted items) → annotate (strike closed messages) → post new. Keep it.
- **Do not** add Gmail/ClickUp link building — `_ensure_permalink` covers Slack only; other sources are out of scope (the spec's stub seam is intentionally absent until those sources exist).
- **Rate limits are not specially handled.** `_http` does no retry/backoff, and a `429` surfaces as a `urllib.error.HTTPError` (not a `SlackError`), so it escapes the per-item guards and the whole notifier pass aborts for that run via the pipeline's `except Exception`. That is acceptable: posting is idempotent (`dm_ts IS NULL`), so the next scheduled run resumes the un-posted remainder. A first-run backlog of a few dozen messages is well under Slack's per-minute `chat.postMessage` ceiling. Do not add throttling in this plan.

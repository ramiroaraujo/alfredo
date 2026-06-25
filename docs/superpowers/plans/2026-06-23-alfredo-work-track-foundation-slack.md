# Alfredo Work Track — Plan 1: Foundation + Slack — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up the work track (separate datastore + `alfredo work …` CLI) and make `alfredo work run` collect Slack action items directed at Ramiro into `~/.alfredo/alfredo-work.db`.

**Architecture:** Reuse the personal engine unchanged. Shared functions gain *backward-compatible* optional kwargs (a DB path, a classifier prompt path + context map, extra item columns) so personal behavior is byte-for-byte identical. New work-only code lives under `alfredo/work/` + `alfredo/sources/slack.py` + a work classifier prompt. The Slack source talks to the Slack Web API over HTTPS via stdlib `urllib` (no new dependency), with an injectable HTTP caller so tests never hit the network.

**Tech Stack:** Python 3.11+ (stdlib only: `sqlite3`, `tomllib`, `urllib`, `subprocess`), pytest, `claude -p` headless classifier, Slack Web API (user token).

Spec: `docs/superpowers/specs/2026-06-23-alfredo-work-track-design.md` (§3.0–3.3, §3.6–3.8). Plans 2 (Willow Gmail) and 3 (ClickUp) follow.

## Global Constraints

- **No new dependencies.** HTTP via `urllib.request` only.
- **Personal flow unchanged.** Every edit to a shared module (`config.py`, `db.py`, `classifier.py`, `cli.py`) is an *additive, default-preserving* change. After each task, the full existing suite must still pass: `pytest -q`.
- **Secrets from env only.** The Slack token is read from `os.environ["SLACK_BOT_TOKEN"]` at call time — never written to repo, toml, DB, or logs. Tests pass a literal fake token and an injected HTTP caller.
- **Separate datastore.** Work data lives in `config.WORK_DB_PATH` (`~/.alfredo/alfredo-work.db`), with two extra nullable `items` columns `ext_status`, `ext_url` (used by Plan 3; created now).
- **Candidate `ts` is RFC3339** for every source (classifier date display + watermark ordering). Slack epoch `ts` is converted on the way in and back to epoch when calling `conversations.history`.
- **TDD**: write the failing test first, watch it fail, implement minimally, watch it pass, commit. One logical change per commit.
- Tests use **100% synthetic** ids/names (no real Slack ids, emails, or tokens), matching `tests/conftest.py`.

---

### Task 1: Work foundation — config, DB parameterization, `work_conn()`, test fixtures

**Files:**
- Modify: `alfredo/config.py` (append work constants + accessors)
- Modify: `alfredo/db.py:19-39` (`connect`, `_migrate`, `init_db` gain optional params)
- Create: `alfredo/work/__init__.py`
- Create: `alfredo/work/context.py`
- Modify: `tests/conftest.py` (append `WORK_CONFIG_TOML` + `work_db` fixture)
- Test: `tests/test_work_foundation.py`

**Interfaces:**
- Produces:
  - `config.WORK_DB_PATH: Path`, `config.WORK_ITEM_COLUMNS: tuple[tuple[str,str],...]`, `config.SLACK_TOKEN_ENV: str`
  - `config.load_work() -> dict`, `config.work_slack_user_id() -> str`, `config.work_slack_workspace() -> str`, `config.work_email() -> str`
  - `db.connect(path: Path | None = None) -> sqlite3.Connection`
  - `db.init_db(conn, extra_item_columns: tuple = ()) -> None`
  - `alfredo.work.context.work_conn() -> sqlite3.Connection` (connects + inits the work DB)
  - `alfredo.work.context.WORK_PROMPT: Path`, `alfredo.work.context.WORK_CONTEXT: str`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_work_foundation.py
from alfredo import config, db


def test_work_conn_has_ext_columns(work_db):
    from alfredo.work.context import work_conn
    conn = work_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "ext_status" in cols and "ext_url" in cols
    # uses the work DB file, not the personal one
    assert str(config.WORK_DB_PATH) == str(work_db)


def test_personal_init_has_no_ext_columns(tmp_db):
    conn = db.connect()            # defaults to config.DB_PATH (personal)
    db.init_db(conn)               # no extra columns
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "ext_status" not in cols


def test_work_config_accessors(work_db):
    assert config.work_slack_user_id() == "U_TEST"
    assert config.work_slack_workspace() == "exampleworkspace"
    assert config.work_email() == "ramiro@example.com"
```

Add the fixture + synthetic toml to `tests/conftest.py`:

```python
# append to tests/conftest.py
WORK_CONFIG_TOML = '''\
work_email = "ramiro@example.com"
slack_user_id = "U_TEST"
slack_workspace = "exampleworkspace"
'''


@pytest.fixture
def work_db(tmp_path, monkeypatch):
    """Temp work DB + synthetic alfredo-work.local.toml; redirects config paths."""
    from alfredo import config

    monkeypatch.setattr(config, "ALFREDO_HOME", tmp_path)
    monkeypatch.setattr(config, "WORK_DB_PATH", tmp_path / "alfredo-work.db")
    monkeypatch.setenv("ALFREDO_WORK_CONFIG", str(tmp_path / "alfredo-work.local.toml"))
    (tmp_path / "alfredo-work.local.toml").write_text(WORK_CONFIG_TOML)
    return tmp_path / "alfredo-work.db"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_work_foundation.py -q`
Expected: FAIL — `AttributeError: module 'alfredo.config' has no attribute 'WORK_DB_PATH'` / no module `alfredo.work`.

- [ ] **Step 3: Implement**

Append to `alfredo/config.py`:

```python
# --- Work track (Slack / Willow Gmail / ClickUp) ---
WORK_DB_PATH = ALFREDO_HOME / "alfredo-work.db"
WORK_ITEM_COLUMNS = (("ext_status", "TEXT"), ("ext_url", "TEXT"))
SLACK_TOKEN_ENV = "SLACK_BOT_TOKEN"


def _work_config_path() -> Path:
    override = os.environ.get("ALFREDO_WORK_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo-work.local.toml"


def load_work() -> dict:
    path = _work_config_path()
    return tomllib.loads(path.read_text()) if path.exists() else {}


def work_slack_user_id() -> str:
    return load_work().get("slack_user_id", "")


def work_slack_workspace() -> str:
    return load_work().get("slack_workspace", "")


def work_email() -> str:
    return load_work().get("work_email", "")
```

> Note: `WORK_DB_PATH`/`ALFREDO_HOME` are evaluated at import. The `work_db` fixture
> `monkeypatch.setattr`s both, and `work_conn()` reads `config.WORK_DB_PATH` at call time, so the
> redirect is honored.

Edit `alfredo/db.py` — parameterize `connect` / `_migrate` / `init_db` (defaults preserve current behavior):

```python
def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _migrate(conn: sqlite3.Connection, columns) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    for name, decl in columns:
        if name not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {name} {decl}")


def init_db(conn: sqlite3.Connection, extra_item_columns: tuple = ()) -> None:
    conn.executescript(_SCHEMA.read_text())
    _migrate(conn, _ITEM_COLUMNS + tuple(extra_item_columns))
    conn.commit()
```

Create `alfredo/work/__init__.py` (empty) and `alfredo/work/context.py`:

```python
"""Work-track seam: paths, classifier context, and the work DB connection."""
from __future__ import annotations

from pathlib import Path

from alfredo import config, db

WORK_PROMPT = Path(__file__).parent.parent / "classifier_work_prompt.md"

WORK_CONTEXT = (
    "You are the assistant of Ramiro Araujo (you@example.com, Slack @you), "
    "a developer at Willow. Surface ONLY what needs a personal action or reply from Ramiro."
)


def work_conn():
    conn = db.connect(config.WORK_DB_PATH)
    db.init_db(conn, extra_item_columns=config.WORK_ITEM_COLUMNS)
    return conn
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_work_foundation.py -q && pytest -q`
Expected: new tests PASS; full suite still PASS (personal `init_db`/`connect` unaffected).

- [ ] **Step 5: Commit**

```bash
git add alfredo/config.py alfredo/db.py alfredo/work/__init__.py alfredo/work/context.py tests/conftest.py tests/test_work_foundation.py
git commit -m "feat(work): work datastore foundation (config, DB params, work_conn)"
```

---

### Task 2: Slack transport — `slack_call` + ts helpers

**Files:**
- Create: `alfredo/sources/slack.py`
- Test: `tests/test_slack_source.py`

**Interfaces:**
- Consumes: `Candidate`, `SELF_SENDER` from `alfredo.sources.base`.
- Produces:
  - `slack.HttpCaller = Callable[[str, dict, str], dict]` (method, params, token) → parsed JSON
  - `slack.slack_call(method: str, params: dict, *, token: str, http: HttpCaller = _http) -> dict` (raises `slack.SlackError` on `ok=false`)
  - `slack.SlackError`, `slack.MENTIONS_EXT_ID = "slack:mentions"`
  - `slack._ts_to_rfc3339(ts: str) -> str`, `slack._rfc3339_to_epoch(ts: str) -> str`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_slack_source.py
import pytest
from alfredo.sources import slack


def fake_http(responses):
    """responses: dict method -> dict. Returns a (method, params, token) caller."""
    calls = []

    def http(method, params, token):
        calls.append((method, params, token))
        return responses[method]

    http.calls = calls
    return http


def test_slack_call_ok_returns_payload():
    http = fake_http({"auth.test": {"ok": True, "user_id": "U_TEST"}})
    out = slack.slack_call("auth.test", {}, token="t", http=http)
    assert out["user_id"] == "U_TEST"
    assert http.calls[0] == ("auth.test", {}, "t")


def test_slack_call_raises_on_error():
    http = fake_http({"conversations.history": {"ok": False, "error": "not_in_channel"}})
    with pytest.raises(slack.SlackError) as e:
        slack.slack_call("conversations.history", {"channel": "C1"}, token="t", http=http)
    assert "not_in_channel" in str(e.value)


def test_ts_roundtrip():
    rfc = slack._ts_to_rfc3339("1718900000.000100")
    assert rfc.endswith("Z") and rfc.startswith("2024-")
    assert slack._rfc3339_to_epoch(rfc).startswith("1718900000")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_slack_source.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'alfredo.sources.slack'`.

- [ ] **Step 3: Implement**

```python
# alfredo/sources/slack.py
"""Slack source (user-token Web API). No CLI exists; we hit slack.com/api over HTTPS.
HTTP is injectable (HttpCaller) so tests never touch the network."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone

from alfredo.sources.base import Candidate, SELF_SENDER

_API = "https://slack.com/api/"
HttpCaller = Callable[[str, dict, str], dict]

MENTIONS_EXT_ID = "slack:mentions"


class SlackError(Exception):
    pass


def _http(method: str, params: dict, token: str) -> dict:
    url = _API + method + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:   # noqa: S310 (fixed https host)
        return json.loads(resp.read().decode())


def slack_call(method: str, params: dict, *, token: str, http: HttpCaller = _http) -> dict:
    data = http(method, params, token)
    if not data.get("ok"):
        raise SlackError(f"slack {method} failed: {data.get('error')!r}")
    return data


def _ts_to_rfc3339(ts: str) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rfc3339_to_epoch(ts: str) -> str:
    dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return str(dt.timestamp())
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_slack_source.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(work): Slack Web API transport (slack_call + ts helpers)"
```

---

### Task 3: Slack discovery — register DMs/mpims + the mentions pseudo-channel

**Files:**
- Modify: `alfredo/sources/slack.py` (add `_user_name`, `discover_slack_conversations`)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Consumes: `db.get_channel_by_ext`, `db.upsert_channel`.
- Produces:
  - `slack._user_name(user_id, *, token, http, cache: dict) -> str`
  - `slack.discover_slack_conversations(conn, *, token, http=_http) -> list[str]` (newly-registered ext_ids)

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_slack_source.py
from alfredo import db


def test_discover_registers_dms_and_mentions(work_db):
    from alfredo.work.context import work_conn
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [
            {"id": "D1", "is_im": True, "user": "U_BOB"},
            {"id": "G1", "is_mpim": True, "name": "mpdm-ramiro--bob-1"},
        ]},
        "users.info": {"ok": True, "user": {"real_name": "Bob Builder"}},
    })
    new = slack.discover_slack_conversations(conn, token="t", http=http)
    assert set(new) == {"D1", "G1"}
    chans = {r["ext_id"]: r for r in db.channels_by_tier(conn, ["core", "watch"])}
    assert chans["slack:mentions"]["tier"] == "core"
    assert chans["D1"]["tier"] == "watch" and "Bob Builder" in chans["D1"]["name"]
    assert chans["G1"]["tier"] == "watch"
    # idempotent: a second run registers nothing new
    assert slack.discover_slack_conversations(conn, token="t", http=http) == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_slack_source.py::test_discover_registers_dms_and_mentions -q`
Expected: FAIL — `AttributeError: module 'alfredo.sources.slack' has no attribute 'discover_slack_conversations'`.

- [ ] **Step 3: Implement** (append to `alfredo/sources/slack.py`)

```python
from alfredo import db


def _user_name(user_id, *, token, http, cache: dict) -> str:
    if not user_id:
        return "?"
    if user_id in cache:
        return cache[user_id]
    try:
        u = (slack_call("users.info", {"user": user_id}, token=token, http=http).get("user") or {})
        name = u.get("real_name") or u.get("name") or user_id
    except SlackError:
        name = user_id
    cache[user_id] = name
    return name


def discover_slack_conversations(conn, *, token, http=_http) -> list[str]:
    """Register the mentions pseudo-channel (core) + each DM/group-DM (watch)."""
    if db.get_channel_by_ext(conn, MENTIONS_EXT_ID) is None:
        db.upsert_channel(conn, kind="slack", ext_id=MENTIONS_EXT_ID,
                          name="@mentions", tier="core")
    data = slack_call("conversations.list", {"types": "im,mpim", "limit": 1000},
                      token=token, http=http)
    cache: dict = {}
    nuevos: list[str] = []
    for c in data.get("channels") or []:
        ext_id = c["id"]
        if db.get_channel_by_ext(conn, ext_id) is not None:
            continue
        if c.get("is_im"):
            name = "DM " + _user_name(c.get("user"), token=token, http=http, cache=cache)
        else:
            name = c.get("name") or ext_id
        db.upsert_channel(conn, kind="slack", ext_id=ext_id, name=name, tier="watch")
        nuevos.append(ext_id)
    return nuevos
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_source.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(work): Slack discovery (DMs/mpims as watch, mentions channel as core)"
```

---

### Task 4: Slack conversation collector — `collect_slack_history`

**Files:**
- Modify: `alfredo/sources/slack.py` (add `collect_slack_history`)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Produces: `slack.collect_slack_history(ext_id: str, name: str, *, token, http=_http, oldest: str | None, self_user_id: str, names: dict) -> list[Candidate]`
  - `Candidate.channel_kind="slack"`, `channel_ext_id=ext_id`, `source_ref=f"{ext_id}:{slack_ts}"`, `ts`=RFC3339, own messages tagged `SELF_SENDER`.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_slack_source.py
def test_collect_history_parses_and_tags_self():
    http = fake_http({
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "can you review my PR?"},
            {"user": "U_TEST", "ts": "1718900200.000300", "text": "on it"},
            {"subtype": "channel_join", "user": "U_BOB", "ts": "1718900050.0", "text": "joined"},
            {"user": "U_BOB", "ts": "1718900300.000400", "text": "   "},
        ]},
        "users.info": {"ok": True, "user": {"real_name": "Bob Builder"}},
    })
    cands = slack.collect_slack_history(
        "D1", "DM Bob", token="t", http=http, oldest="1718900000",
        self_user_id="U_TEST", names={})
    by = {c.source_ref: c for c in cands}
    assert set(by) == {"D1:1718900100.000200", "D1:1718900200.000300"}  # subtype + blank dropped
    assert by["D1:1718900100.000200"].sender == "Bob Builder"
    assert by["D1:1718900200.000300"].sender == "Ramiro (vos)"          # SELF_SENDER
    assert by["D1:1718900100.000200"].ts.startswith("2024-") and by["D1:1718900100.000200"].ts.endswith("Z")
    # oldest forwarded to the API
    assert http.calls[0][1]["oldest"] == "1718900000"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_slack_source.py::test_collect_history_parses_and_tags_self -q`
Expected: FAIL — no attribute `collect_slack_history`.

- [ ] **Step 3: Implement** (append to `alfredo/sources/slack.py`)

```python
def collect_slack_history(ext_id: str, name: str, *, token, http=_http,
                          oldest: str | None, self_user_id: str, names: dict) -> list[Candidate]:
    params = {"channel": ext_id, "limit": 200}
    if oldest:
        params["oldest"] = oldest
    data = slack_call("conversations.history", params, token=token, http=http)
    out: list[Candidate] = []
    for m in reversed(data.get("messages") or []):   # history returns newest-first
        if m.get("subtype"):                          # joins/leaves/bot noise
            continue
        text = (m.get("text") or "").strip()
        if not text:
            continue
        ts = m["ts"]
        is_self = m.get("user") == self_user_id
        sender = SELF_SENDER if is_self else _user_name(m.get("user"), token=token, http=http, cache=names)
        out.append(Candidate.from_text(
            channel_kind="slack", channel_ext_id=ext_id, channel_name=name,
            source_ref=f"{ext_id}:{ts}", sender=sender, ts=_ts_to_rfc3339(ts), text=text))
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_source.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(work): Slack conversation collector (history -> Candidates, self as ack context)"
```

---

### Task 5: Slack mentions collector — `collect_slack_mentions`

**Files:**
- Modify: `alfredo/sources/slack.py` (add `collect_slack_mentions`)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Produces: `slack.collect_slack_mentions(*, user_id: str, token, http=_http, after_date: str | None) -> list[Candidate]`
  - Candidates land on `channel_ext_id=MENTIONS_EXT_ID`; `source_ref=f"{origin_channel_id}:{ts}"`; text prefixed `(in #channel)`.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_slack_source.py
def test_collect_mentions_builds_query_and_candidates():
    http = fake_http({"search.messages": {"ok": True, "messages": {"matches": [
        {"ts": "1718900400.000100", "text": "<@U_TEST> can you deploy this?",
         "username": "alice", "channel": {"id": "C9", "name": "eng-releases"}},
        {"ts": "1718900500.000100", "text": "  ", "channel": {"id": "C9", "name": "eng-releases"}},
    ]}}})
    cands = slack.collect_slack_mentions(user_id="U_TEST", token="t", http=http, after_date="2024-06-01")
    assert [c.source_ref for c in cands] == ["C9:1718900400.000100"]   # blank dropped
    c = cands[0]
    assert c.channel_ext_id == "slack:mentions"
    assert "eng-releases" in c.text and "deploy" in c.text
    q = http.calls[0][1]["query"]
    assert "<@U_TEST>" in q and "after:2024-06-01" in q
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_slack_source.py::test_collect_mentions_builds_query_and_candidates -q`
Expected: FAIL — no attribute `collect_slack_mentions`.

- [ ] **Step 3: Implement** (append to `alfredo/sources/slack.py`)

```python
def collect_slack_mentions(*, user_id: str, token, http=_http,
                           after_date: str | None) -> list[Candidate]:
    query = f"<@{user_id}>"
    if after_date:
        query += f" after:{after_date}"
    data = slack_call("search.messages", {"query": query, "count": 100, "sort": "timestamp"},
                      token=token, http=http)
    matches = ((data.get("messages") or {}).get("matches")) or []
    out: list[Candidate] = []
    for m in matches:
        text = (m.get("text") or "").strip()
        if not text:
            continue
        ts = m["ts"]
        chan = m.get("channel") or {}
        chan_name = chan.get("name") or chan.get("id") or "?"
        out.append(Candidate.from_text(
            channel_kind="slack", channel_ext_id=MENTIONS_EXT_ID, channel_name="@mentions",
            source_ref=f"{chan.get('id')}:{ts}", sender=m.get("username") or "?",
            ts=_ts_to_rfc3339(ts), text=f"(in #{chan_name}) {text}"))
    return out
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_slack_source.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(work): Slack mentions collector (search.messages -> Candidates)"
```

---

### Task 6: Work collector orchestration — `collect_work`

**Files:**
- Create: `alfredo/work/collector.py`
- Test: `tests/test_work_collector.py`

**Interfaces:**
- Consumes: `db.channels_by_tier`, `db.get_watermark`, the three `slack.collect_*`/`discover_*` functions, `config.work_slack_user_id`, `config.SEED_DAYS`, `config.SLACK_TOKEN_ENV`.
- Produces: `work.collector.collect_work(conn, *, token: str | None = None, http=slack._http, now: datetime | None = None, seed_days: int = config.SEED_DAYS) -> list[Candidate]`
  - Mentions channel → date-based `after`; conversation channels → epoch `oldest` from RFC3339 watermark; falls back to `seed_days` floor when no watermark.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_work_collector.py
from datetime import datetime, timezone

from alfredo import db
from alfredo.sources import slack
from alfredo.work import collector as work_collector
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def test_collect_work_discovers_then_collects(work_db):
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U_BOB"}]},
        "users.info": {"ok": True, "user": {"real_name": "Bob"}},
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "need your sign-off"}]},
        "search.messages": {"ok": True, "messages": {"matches": [
            {"ts": "1718900400.000100", "text": "<@U_TEST> ship it?", "username": "alice",
             "channel": {"id": "C9", "name": "eng"}}]}},
    })
    cands = work_collector.collect_work(
        conn, token="t", http=http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    refs = {c.source_ref for c in cands}
    assert "D1:1718900100.000200" in refs        # DM history
    assert "C9:1718900400.000100" in refs         # mention
    # search query used a date floor (seed window), not an epoch
    search_query = next(p["query"] for (m, p, _t) in http.calls if m == "search.messages")
    assert "after:2024-05" in search_query
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_work_collector.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'alfredo.work.collector'`.

- [ ] **Step 3: Implement**

```python
# alfredo/work/collector.py
"""Work-track collection orchestration. Plan 1: Slack only."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from alfredo import config, db
from alfredo.sources import slack
from alfredo.sources.base import Candidate
from alfredo.sources.slack import MENTIONS_EXT_ID


def collect_work(conn, *, token: str | None = None, http=slack._http,
                 now: datetime | None = None, seed_days: int = config.SEED_DAYS) -> list[Candidate]:
    token = token or os.environ[config.SLACK_TOKEN_ENV]
    now = now or datetime.now(timezone.utc)
    seed_floor = now - timedelta(days=seed_days)
    user_id = config.work_slack_user_id()

    slack.discover_slack_conversations(conn, token=token, http=http)

    out: list[Candidate] = []
    names: dict = {}
    for ch in db.channels_by_tier(conn, ["core", "watch"]):
        if ch["kind"] != "slack":
            continue
        wm = db.get_watermark(conn, ch["ext_id"])
        if ch["ext_id"] == MENTIONS_EXT_ID:
            after_date = wm["last_ts"][:10] if wm and wm["last_ts"] else seed_floor.strftime("%Y-%m-%d")
            out += slack.collect_slack_mentions(user_id=user_id, token=token, http=http,
                                                after_date=after_date)
        else:
            oldest = (slack._rfc3339_to_epoch(wm["last_ts"]) if wm and wm["last_ts"]
                      else str(seed_floor.timestamp()))
            out += slack.collect_slack_history(ch["ext_id"], ch["name"], token=token, http=http,
                                               oldest=oldest, self_user_id=user_id, names=names)
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_work_collector.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/collector.py tests/test_work_collector.py
git commit -m "feat(work): collect_work orchestration (Slack discovery + history + mentions)"
```

---

### Task 7: Work classifier prompt + classifier parameterization

**Files:**
- Modify: `alfredo/classifier.py:42-56,68-94` (`build_prompt`, `classify`, `_classify_chunk` gain `prompt_path` + `context`)
- Create: `alfredo/classifier_work_prompt.md`
- Test: `tests/test_classifier_work.py`

**Interfaces:**
- Produces (backward-compatible):
  - `classifier.build_prompt(cands, *, today, dismissed_hints, prompt_path=_PROMPT, context: dict | None = None) -> str` — replaces `{{TODAY}}`, `{{DISMISSED}}`, `{{MESSAGES}}` always, plus every `key` in `context` as `{{key}}`. Default `context` reproduces personal `{"FAMILY_MAP", "PEOPLE_MAP"}`.
  - `classifier.classify(cands, *, today, dismissed_hints=(), run=run_cmd, prompt_path=_PROMPT, context=None)`.
- The work classifier emits the **same JSON contract** the parser already expects (`ref`, `kind` ∈ accion/aviso/dudoso/ruido, `title`, `detail`, `due_date`, `due_time`, `location`, `amount`, `who`, `confidence`, `agent_question`, `urgency`).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_classifier_work.py
from alfredo import classifier
from alfredo.sources.base import Candidate
from alfredo.work.context import WORK_PROMPT, WORK_CONTEXT


def _cand():
    return Candidate.from_text(channel_kind="slack", channel_ext_id="D1", channel_name="DM Bob",
                               source_ref="D1:1", sender="Bob", ts="2026-06-20T10:00:00Z",
                               text="can you deploy the release?")


def test_work_prompt_used_and_context_injected():
    captured = {}

    def run(args, **kw):
        captured["prompt"] = args[args.index("-p") + 1]
        return '{"is_error": false, "result": "[]"}'

    classifier.classify([_cand()], today="2026-06-23", run=run,
                        prompt_path=WORK_PROMPT, context={"WORK_CONTEXT": WORK_CONTEXT})
    assert "Willow" in captured["prompt"]              # work context injected
    assert "{{WORK_CONTEXT}}" not in captured["prompt"]  # placeholder resolved
    assert "deploy the release" in captured["prompt"]   # message rendered


def test_personal_classify_unchanged(local_config):
    captured = {}

    def run(args, **kw):
        captured["prompt"] = args[args.index("-p") + 1]
        return '{"is_error": false, "result": "[]"}'

    classifier.classify([_cand()], today="2026-06-23", run=run)  # defaults = personal prompt
    assert "{{FAMILY_MAP}}" not in captured["prompt"]   # personal placeholders still resolved
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_classifier_work.py -q`
Expected: FAIL — `classify()`/`build_prompt()` reject `prompt_path`/`context` kwargs (`TypeError`).

- [ ] **Step 3: Implement** — edit `alfredo/classifier.py`:

```python
def build_prompt(cands, *, today, dismissed_hints, prompt_path=_PROMPT, context=None) -> str:
    if context is None:
        context = {"FAMILY_MAP": config.family_map(), "PEOPLE_MAP": config.people_map()}
    lines = [
        f"[{c.source_ref}] (canal: {c.channel_name}; de: {c.sender}; fecha: {(c.ts or '?')[:10]}) {c.text}"
        for c in cands
    ]
    dismissed = ""
    if dismissed_hints:
        dismissed = ("Patrones que el usuario ya descartó antes (tratá similares como ruido):\n"
                     + "\n".join(f"- {h}" for h in dismissed_hints))
    text = (prompt_path.read_text()
            .replace("{{TODAY}}", today)
            .replace("{{DISMISSED}}", dismissed)
            .replace("{{MESSAGES}}", "\n".join(lines)))
    for key, val in context.items():
        text = text.replace(f"{{{{{key}}}}}", val or "")
    return text


def classify(cands, *, today, dismissed_hints=(), run=run_cmd, prompt_path=_PROMPT, context=None):
    verdicts = []
    for i in range(0, len(cands), CHUNK_SIZE):
        verdicts += _classify_chunk(cands[i:i + CHUNK_SIZE], today=today,
                                    dismissed_hints=dismissed_hints, run=run,
                                    prompt_path=prompt_path, context=context)
    return verdicts


def _classify_chunk(cands, *, today, dismissed_hints, run, prompt_path=_PROMPT, context=None):
    if not cands:
        return []
    prompt = build_prompt(cands, today=today, dismissed_hints=list(dismissed_hints),
                          prompt_path=prompt_path, context=context)
    # ... rest unchanged (args build, run, parse) ...
```

Create `alfredo/classifier_work_prompt.md`:

```markdown
{{WORK_CONTEXT}}

Today is {{TODAY}}. You receive Slack messages (DMs, group DMs, and channel @mentions of Ramiro).
For EACH message decide if it needs a personal action or reply from Ramiro, and return a JSON array.

Per message output an object:
{"ref": "<the [ref] in brackets>", "kind": "accion|aviso|ruido|dudoso",
 "title": "<short imperative>", "detail": "<one line of context or null>",
 "due_date": "YYYY-MM-DD or null", "due_time": "HH:MM or null",
 "location": null, "amount": null, "who": "<who is asking, or null>",
 "confidence": 0.0-1.0, "agent_question": "<why unsure, only for dudoso, else null>",
 "urgency": "none|low|medium|high"}

Rubric (work):
- accion: needs Ramiro to do or answer something — a direct question/request to him, a code/PR/deploy
  ask, a blocker someone needs him to unblock, a decision only he can make.
- aviso: a dated work event with no explicit ask (a meeting, a deadline announcement).
- ruido: FYI, automated notifications, social chatter, things already handled by someone else.
- dudoso: a real possible ask but you are not sure → kind "dudoso" + agent_question. When unsure,
  DO NOT guess accion; mark dudoso.

Context signals:
- Messages from "Ramiro (vos)" are Ramiro's OWN replies — they are context only, NEVER an accion, and
  NEVER the ref of an item. If Ramiro already replied resolving the ask, lower urgency or mark ruido.
- Resolve relative dates ("tomorrow", "Monday") against each message's `fecha:`, NOT against today.

Anchor urgency to Slack messages directed at Ramiro as high by default.

Resolve any pattern below as ruido:
{{DISMISSED}}

Messages:
{{MESSAGES}}

Return ONLY the JSON array.
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_classifier_work.py -q && pytest tests/test_classifier.py -q`
Expected: PASS (both the new work tests and the existing classifier tests).

- [ ] **Step 5: Commit**

```bash
git add alfredo/classifier.py alfredo/classifier_work_prompt.md tests/test_classifier_work.py
git commit -m "feat(work): parameterize classifier (prompt_path + context) + work prompt"
```

---

### Task 8: Work pipeline — `run_work_pipeline`

**Files:**
- Create: `alfredo/work/pipeline.py`
- Test: `tests/test_work_pipeline.py`

**Interfaces:**
- Consumes: `work.collector.collect_work`, `classifier.classify` (work prompt/context), `deduper.resolve`/`ResolveResult`, `store.recent_dismissed_titles`/`apply_verdicts`/`update_item_fields`/`advance_watermarks`, `WORK_PROMPT`/`WORK_CONTEXT`.
- Produces: `work.pipeline.run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None) -> dict` → `{"candidates", "items", "new_by_kind"}`. No reminders/notifier (ingestion phase).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_work_pipeline.py
from datetime import datetime, timezone

from alfredo.work.context import work_conn
from alfredo.work.pipeline import run_work_pipeline
from tests.test_slack_source import fake_http


def test_pipeline_end_to_end(work_db, monkeypatch):
    conn = work_conn()
    http = fake_http({
        "conversations.list": {"ok": True, "channels": [{"id": "D1", "is_im": True, "user": "U_BOB"}]},
        "users.info": {"ok": True, "user": {"real_name": "Bob"}},
        "conversations.history": {"ok": True, "messages": [
            {"user": "U_BOB", "ts": "1718900100.000200", "text": "can you review PR 42?"}]},
        "search.messages": {"ok": True, "messages": {"matches": []}},
    })

    # isolate dedup: identity (its own LLM behavior is tested elsewhere)
    import alfredo.work.pipeline as P
    monkeypatch.setattr(P.deduper, "resolve",
                        lambda conn, cands, verdicts, **k: P.deduper.ResolveResult(new_items=verdicts, updates=[]))

    def run(args, **kw):   # claude -p classifier
        return ('{"is_error": false, "result": "[{\\"ref\\": \\"D1:1718900100.000200\\", '
                '\\"kind\\": \\"accion\\", \\"title\\": \\"Review PR 42\\", \\"urgency\\": \\"high\\"}]"}')

    res = run_work_pipeline(conn, token="t", http=http, run=run,
                            now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    assert res["items"] == 1
    row = conn.execute("SELECT kind, title, urgency FROM items").fetchone()
    assert (row["kind"], row["title"], row["urgency"]) == ("accion", "Review PR 42", "high")
    # watermark advanced for the DM channel
    assert conn.execute("SELECT count(*) FROM watermarks WHERE channel_ext_id='D1'").fetchone()[0] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_work_pipeline.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'alfredo.work.pipeline'`.

- [ ] **Step 3: Implement**

```python
# alfredo/work/pipeline.py
"""Work-track pipeline: collect (Slack) -> classify -> dedup -> store. No reminders/notifier yet."""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from alfredo import classifier, deduper, store
from alfredo.shell import run_cmd
from alfredo.sources import slack
from alfredo.work import collector as work_collector
from alfredo.work.context import WORK_CONTEXT, WORK_PROMPT


def run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None) -> dict:
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
    run = run or run_cmd

    cands = work_collector.collect_work(conn, token=token, http=http, now=now)
    hints = store.recent_dismissed_titles(conn)
    verdicts = classifier.classify(cands, today=today, dismissed_hints=hints, run=run,
                                   prompt_path=WORK_PROMPT, context={"WORK_CONTEXT": WORK_CONTEXT})
    try:
        result = deduper.resolve(conn, cands, verdicts, run=run)
    except Exception as e:   # dedup down → insert without dedup, never crash the run
        print(f"deduper falló, insertando sin dedup: {e}", file=sys.stderr)
        result = deduper.ResolveResult(new_items=verdicts, updates=[])
    res = store.apply_verdicts(conn, cands, result.new_items)
    for u in result.updates:
        store.update_item_fields(conn, u.item_id, title=u.title, detail=u.detail,
                                 due_date=u.due_date, due_time=u.due_time, urgency=u.urgency)
    store.advance_watermarks(conn, cands)
    return {"candidates": len(cands), "items": res["inserted"], "new_by_kind": res.get("new_by_kind")}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_work_pipeline.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/pipeline.py tests/test_work_pipeline.py
git commit -m "feat(work): run_work_pipeline (collect -> classify -> dedup -> store)"
```

---

### Task 9: Work CLI — `alfredo work run | items | channels`

**Files:**
- Modify: `alfredo/cli.py` (add `_cmd_work_*` + a `work` nested subparser; add a shared `_print_items` helper)
- Test: `tests/test_work_cli.py`

**Interfaces:**
- Consumes: `work.context.work_conn`, `work.pipeline.run_work_pipeline`, `db.channels_by_tier`.
- Produces CLI: `alfredo work run [--no-...]`, `alfredo work items [--status]`, `alfredo work channels [--tier]`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_work_cli.py
from alfredo import cli, db
from alfredo.work.context import work_conn


def test_work_items_lists_open(work_db, capsys):
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    conn.execute("INSERT INTO items (channel_id, kind, status, title, source_ref) "
                 "VALUES (1,'accion','open','Review PR 42','D1:1')")
    conn.commit()
    assert cli.main(["work", "items"]) == 0
    assert "Review PR 42" in capsys.readouterr().out


def test_work_channels_filters_by_tier(work_db, capsys):
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="slack:mentions", name="@mentions", tier="core")
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    assert cli.main(["work", "channels", "--tier", "core"]) == 0
    out = capsys.readouterr().out
    assert "@mentions" in out and "DM Bob" not in out


def test_work_run_dispatches_pipeline(work_db, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_run_work_pipeline",
                        lambda conn, **k: {"candidates": 3, "items": 1, "new_by_kind": {"accion": 1}})
    assert cli.main(["work", "run"]) == 0
    assert "items_nuevos=1" in capsys.readouterr().out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_work_cli.py -q`
Expected: FAIL — `argparse` error: invalid choice `'work'`.

- [ ] **Step 3: Implement** — edit `alfredo/cli.py`.

Add an indirection used by the test + a shared printer near the other helpers:

```python
def _run_work_pipeline(conn, **kw):   # indirection so tests can monkeypatch cli._run_work_pipeline
    from alfredo.work.pipeline import run_work_pipeline
    return run_work_pipeline(conn, **kw)


def _print_items(rows) -> None:
    for r in rows:
        due = f" vence {r['due_date']}" if r["due_date"] else ""
        q = f"  ❓ {r['agent_question']}" if r["agent_question"] else ""
        print(f"#{r['id']} [{r['status']}] {r['kind']}: {r['title']}{due}{q}")


def _cmd_work_run(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    res = _run_work_pipeline(conn)
    print(f"candidatos={res['candidates']} items_nuevos={res['items']}")
    return 0


def _cmd_work_items(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    if args.status:
        rows = conn.execute("SELECT * FROM items WHERE status=? ORDER BY due_date", (args.status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM items WHERE status IN ('pending_review','open') "
                            "ORDER BY due_date").fetchall()
    _print_items(rows)
    return 0


def _cmd_work_channels(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    tiers = [args.tier] if args.tier else list(_VALID_TIERS)
    for r in db.channels_by_tier(conn, tiers):
        print(f"[{r['tier']:<10}] {r['kind']:<8} {r['ext_id']}  {r['name']}")
    return 0
```

In `main()`, after the existing subparsers and before `args = p.parse_args(argv)`:

```python
    pw = sub.add_parser("work", help="track de trabajo (Slack/Gmail-Willow/ClickUp)")
    wsub = pw.add_subparsers(dest="work_cmd", required=True)

    pwr = wsub.add_parser("run", help="corre el pipeline de trabajo")
    pwr.add_argument("--no-notify", action="store_true")   # reserved; no-op this phase
    pwr.set_defaults(func=_cmd_work_run)

    pwi = wsub.add_parser("items", help="lista items de trabajo")
    pwi.add_argument("--status", default=None)
    pwi.set_defaults(func=_cmd_work_items)

    pwc = wsub.add_parser("channels", help="lista canales de trabajo")
    pwc.add_argument("--tier", dest="tier", default=None)
    pwc.set_defaults(func=_cmd_work_channels)
```

> Optionally DRY: refactor the personal `_cmd_items` body to call `_print_items(rows)` too — behavior
> identical, existing tests stay green. Keep it only if the personal `items` test still passes.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_work_cli.py -q && pytest -q`
Expected: new tests PASS; **full suite PASS** (personal CLI unaffected).

- [ ] **Step 5: Commit**

```bash
git add alfredo/cli.py tests/test_work_cli.py
git commit -m "feat(work): alfredo work CLI (run | items | channels)"
```

---

## Manual smoke test (after Task 9, real APIs)

Not automated (needs the live token). With `SLACK_BOT_TOKEN` exported and `~/.alfredo/alfredo-work.local.toml` populated (`slack_user_id="U00000000"`, `slack_workspace="your-workspace"`, `work_email="you@example.com"`):

```bash
python -m alfredo work run            # discovers DMs/mpims, sweeps SEED_DAYS, classifies
python -m alfredo work items          # inspect the distilled action items
python -m alfredo work channels       # see registered Slack conversations + tiers
```

Expect a small number of `accion` items (DMs + @mentions needing a reply). Re-running advances watermarks → only new messages on the next run.

## Self-review (done)

- **Spec coverage:** §3.0 datastore → Task 1; §3.1 config → Task 1; §3.2 CLI → Task 9; §3.3 Slack (mentions + DMs/mpims + self-as-context) → Tasks 2–6; §3.6 work classifier (message rubric + work context) → Task 7; §3.7 store/dedup reuse → Task 8; §3.8 pipeline → Task 8. ClickUp (§3.5) and Willow Gmail (§3.4) are **out of scope for Plan 1** (Plans 3 and 2).
- **Deferred in Plan 1 (intentional):** Slack permalink → `ext_url` (Candidate carries no permalink; items remain traceable by channel+ts — added later without blocking); reminders/notifier/presentation (whole-phase deferral per spec §7).
- **Type consistency:** `slack._http` is the single default HTTP caller threaded through every collector and the pipeline; `MENTIONS_EXT_ID` is one constant; `collect_slack_history` takes `names` (shared cache) consistently from `collect_work`; `classify(prompt_path, context)` signature matches its call in `pipeline.py` and `test_classifier_work.py`; `Candidate.source_ref` format `"{channel}:{ts}"` is identical in history, mentions, and every test assertion.
- **No placeholders:** every step has runnable code + exact commands/paths.

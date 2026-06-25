# Work track v2-3 — Cadence / Scheduling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the work track on a schedule — a fast incremental pass 4×/day plus one daily `--broad` re-read — and close the v2-2 search cap by paginating `search.messages`, so nothing pending is lost between runs.

**Architecture:** Three code-level pieces plus a scheduling layer. (1) Paginate `search.messages` via a shared `_search_all_pages` helper (bounded), used by both the mentions collector and the follow-up search, removing the 100-match cap. (2) A `broad` mode: `collect_work(broad=True)` ignores watermarks and re-reads a fixed `WORK_SEED_DAYS` (7-day) incoming window from scratch; threaded through `run_work_pipeline` and a `work run --broad` CLI flag. (3) A launchd cadence mirroring the existing `wacli-sync` agent: a work cron wrapper + two LaunchAgent plist templates (recurring 4×/day, broad 1×/day). The follow-up pass is already a full rescan, so `broad` only affects the incoming pass.

**Tech Stack:** Python 3.14, stdlib only, SQLite, `claude -p` (Opus), pytest; bash + launchd plists for scheduling (macOS).

## Global Constraints

- **No new dependencies.** stdlib only; the wrapper uses a portable `mkdir` lock (macOS has no `flock`).
- **Tokens from env only, never committed.** `SLACK_BOT_TOKEN` is NOT written to the repo, a plist, the DB, or logs. The cron wrapper loads it at runtime from a user-managed secret file `~/.alfredo/work.env` (chmod 600), which the USER creates during closeout — the plan never writes the token anywhere.
- **`broad` only bypasses watermarks for the incoming pass**, re-reading the fixed `WORK_SEED_DAYS` (7) floor from scratch. It does NOT widen the window beyond 7 days. The follow-up pass is unchanged (already a full `WORK_FOLLOWUP_DAYS`=14 rescan, not watermark-bounded).
- **Pagination is bounded.** `search.messages` is paged up to `_SEARCH_MAX_PAGES` (5 → 500 matches); if truncated, log to stderr (no silent caps).
- **Backward compatible.** The recurring `work run` (no `--broad`) keeps today's incremental, watermark-based behavior. Personal flow untouched. Existing tests stay green (the single-page `fake_http` must still work → pagination tolerates a missing `messages.paging`).
- **Scheduling install/closeout is user-gated**, like prior phases (it loads a real LaunchAgent and spends tokens).
- **Test command:** `.venv/bin/python -m pytest -q` (NO bare `python` — always `.venv/bin/python`; Python 3.14).

---

## File Structure

- `alfredo/sources/slack.py` — add `_SEARCH_MAX_PAGES`, `_search_all_pages`; route `search_sent_messages` + `collect_slack_mentions` through it. (Modify — Task 1.)
- `alfredo/work/collector.py` — `collect_work(..., broad=False)` bypasses watermarks. (Modify — Task 2.)
- `alfredo/work/pipeline.py` — `run_work_pipeline(..., broad=False)` threads it to the collector. (Modify — Task 2.)
- `alfredo/cli.py` — `work run --broad` flag → `_cmd_work_run` → `_run_work_pipeline`. (Modify — Task 2.)
- `scripts/alfredo-work-cron.sh` — NEW. Work cron wrapper (PATH + secret-file + lock + `python -m alfredo work run "$@"`).
- `scripts/com.ramiroaraujo.alfredo-work.plist` — NEW. Recurring LaunchAgent template (09/13/17/20h).
- `scripts/com.ramiroaraujo.alfredo-work-broad.plist` — NEW. Daily broad LaunchAgent template (07h, `--broad`).
- Tests: `tests/test_slack_source.py`, `tests/test_work_collector.py`, `tests/test_work_pipeline.py`, `tests/test_work_cli.py`.

---

### Task 1: Paginate `search.messages` (close the v2-2 cap)

**Files:**
- Modify: `alfredo/sources/slack.py` (add `_SEARCH_MAX_PAGES`, `_search_all_pages`; reroute the two callers)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Consumes: `slack_call`, existing `search.messages` usage.
- Produces:
  - `_SEARCH_MAX_PAGES = 5` (module constant).
  - `_search_all_pages(query: str, *, token, http, max_pages: int = _SEARCH_MAX_PAGES) -> list[dict]` — issues `search.messages` page by page (`count=100, sort="timestamp", page=N`), accumulates `messages.matches`, stops at the last page (`messages.paging.pages`) or `max_pages`; logs to stderr if truncated. Tolerates a missing `paging` (treats as single page).
  - `search_sent_messages` and `collect_slack_mentions` now collect ALL pages (same return shapes as before: raw matches list / `Candidate` list).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_slack_source.py`:

```python
def test_search_all_pages_follows_paging():
    # search.messages returns paging.pages=2; the helper must fetch both pages.
    def http(method, params, token):
        assert method == "search.messages"
        page = params["page"]
        return {"ok": True, "messages": {
            "paging": {"pages": 2, "page": page},
            "matches": [{"ts": f"{page}.0", "text": f"m{page}", "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("from:<@U1>", token="t", http=http)
    assert [m["ts"] for m in out] == ["1.0", "2.0"]    # both pages collected, in order


def test_search_all_pages_single_page_when_no_paging():
    # A response without messages.paging is treated as a single page (one call).
    calls = []
    def http(method, params, token):
        calls.append(params["page"])
        return {"ok": True, "messages": {"matches": [{"ts": "1.0", "text": "x",
                                                      "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("q", token="t", http=http)
    assert calls == [1] and len(out) == 1              # stopped after page 1


def test_search_all_pages_caps_and_logs(capsys):
    # paging.pages huge → bounded at _SEARCH_MAX_PAGES, with a truncation log.
    def http(method, params, token):
        return {"ok": True, "messages": {"paging": {"pages": 999, "page": params["page"]},
                                         "matches": [{"ts": f"{params['page']}.0", "text": "x",
                                                      "channel": {"id": "C9"}}]}}
    out = slack._search_all_pages("q", token="t", http=http)
    assert len(out) == slack._SEARCH_MAX_PAGES
    assert "trunc" in capsys.readouterr().err.lower()


def test_search_sent_messages_paginates():
    def http(method, params, token):
        page = params["page"]
        return {"ok": True, "messages": {"paging": {"pages": 2, "page": page},
            "matches": [{"ts": f"{page}.1", "text": "ask", "channel": {"id": "C9"}}]}}
    out = slack.search_sent_messages(user_id="U_TEST", token="t", http=http, after_date="2024-06-07")
    assert [m["ts"] for m in out] == ["1.1", "2.1"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -k search_all_pages -v`
Expected: FAIL — `AttributeError: module 'alfredo.sources.slack' has no attribute '_search_all_pages'`.

- [ ] **Step 3: Implement pagination**

In `alfredo/sources/slack.py`, ensure `import sys` is present near the top imports (add it if absent). Add the constant near the other module constants (by `MENTIONS_EXT_ID`):

```python
_SEARCH_MAX_PAGES = 5  # 5 × 100 = 500 matches; search.messages has no cursor, only pages
```

Add the helper (place above `collect_slack_mentions`):

```python
def _search_all_pages(query: str, *, token, http=_http, max_pages: int = _SEARCH_MAX_PAGES) -> list[dict]:
    """search.messages paginado: junta matches de todas las páginas (acotado a max_pages).
    Tolera respuestas sin messages.paging (las trata como página única)."""
    out: list[dict] = []
    page = 1
    while page <= max_pages:
        data = slack_call("search.messages",
                          {"query": query, "count": 100, "sort": "timestamp", "page": page},
                          token=token, http=http)
        msgs = data.get("messages") or {}
        out += msgs.get("matches") or []
        pages = (msgs.get("paging") or {}).get("pages") or 1
        if page >= pages:
            break
        page += 1
    else:
        print(f"slack search: '{query[:40]}' truncado en {max_pages} páginas", file=sys.stderr)
    return out
```

Reroute `search_sent_messages` (replace its `slack_call(...)` + return with the helper):

```python
def search_sent_messages(*, user_id: str, token, http=_http,
                         after_date: str | None) -> list[dict]:
    """Mensajes propios recientes de Ramiro (para detectar asks sin responder)."""
    query = f"from:<@{user_id}>"
    if after_date:
        query += f" after:{after_date}"
    return _search_all_pages(query, token=token, http=http)
```

Reroute `collect_slack_mentions` (replace its `data = slack_call(...)` + `matches = ...` with the helper; keep the Candidate-building loop unchanged):

```python
def collect_slack_mentions(*, user_id: str, token, http=_http,
                           after_date: str | None) -> list[Candidate]:
    query = f"<@{user_id}>"
    if after_date:
        query += f" after:{after_date}"
    matches = _search_all_pages(query, token=token, http=http)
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

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -q`
Expected: PASS — the 4 new tests AND the existing `test_search_sent_messages_builds_from_query` / `test_collect_mentions_builds_query_and_candidates` (their single-page `fake_http` responses have no `paging` → one page, behavior unchanged; the `query` assertions still hold since `page` is an added param).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(slack): paginate search.messages (bounded) — close the 100-match cap"
```

---

### Task 2: `broad` mode (collector + pipeline + CLI)

**Files:**
- Modify: `alfredo/work/collector.py` (`collect_work(..., broad=False)`), `alfredo/work/pipeline.py` (`run_work_pipeline(..., broad=False)`), `alfredo/cli.py` (`--broad` flag + thread it)
- Test: `tests/test_work_collector.py`, `tests/test_work_pipeline.py`, `tests/test_work_cli.py` (append)

**Interfaces:**
- Consumes: existing `collect_work`/`run_work_pipeline`/`_cmd_work_run`.
- Produces:
  - `collect_work(conn, *, token=None, http=slack._http, now=None, seed_days=config.SEED_DAYS, broad: bool = False)` — when `broad`, ignores watermarks and uses `seed_floor` for BOTH the mentions `after_date` and the history `oldest`.
  - `run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None, broad: bool = False)` — passes `broad=broad` to `collect_work`.
  - `work run --broad` CLI flag; `_cmd_work_run` calls `_run_work_pipeline(conn, broad=args.broad)`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_work_collector.py`:

```python
def test_collect_work_broad_ignores_watermark(work_db):
    # With broad=True, a channel that HAS a watermark must still be read from the seed floor
    # (full re-read), not from the watermark — captured via the conversations.history `oldest`.
    conn = work_conn()
    db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Bob", tier="watch")
    db.set_watermark(conn, "D1", "2024-06-20T16:20:00Z", "D1:1718900000.000000")
    seen = {}
    def http(method, params, token):
        if method == "conversations.list":
            return {"ok": True, "channels": []}          # discovery: no new channels
        if method == "conversations.history":
            seen["oldest"] = params.get("oldest")
            return {"ok": True, "messages": []}
        raise AssertionError(method)
    now = datetime(2024, 6, 21, tzinfo=timezone.utc)
    work_collector.collect_work(conn, token="t", http=http, now=now, seed_days=7, broad=True)
    # seed floor = now - 7d = 2024-06-14; its epoch, NOT the 2024-06-20 watermark.
    expected_floor = str((now - timedelta(days=7)).timestamp())
    assert seen["oldest"] == expected_floor
```

Append to `tests/test_work_pipeline.py`:

```python
def test_pipeline_threads_broad_to_collector(work_db, monkeypatch):
    from alfredo.work import pipeline
    captured = {}
    def fake_collect(conn, *, token=None, http=None, now=None, seed_days=7, broad=False):
        captured["broad"] = broad
        return []
    monkeypatch.setattr(pipeline.work_collector, "collect_work", fake_collect)
    monkeypatch.setattr(pipeline.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.followup, "classify_followups", lambda *a, **k: [])
    conn = work_context.work_conn()
    pipeline.run_work_pipeline(conn, token="t", run=lambda *a, **k: "", broad=True)
    assert captured["broad"] is True
```

Append to `tests/test_work_cli.py`:

```python
def test_work_run_broad_flag_threads_through(work_db, monkeypatch, capsys):
    seen = {}
    def fake(conn, **k):
        seen.update(k)
        return {"candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0, "followups_closed": 0}
    monkeypatch.setattr(cli, "_run_work_pipeline", fake)
    assert cli.main(["work", "run", "--broad"]) == 0
    assert seen.get("broad") is True
```

(`tests/test_work_collector.py` already imports `db`, `work_collector`, `work_conn`, `datetime`/`timezone`; add `timedelta` to its datetime import.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_collector.py::test_collect_work_broad_ignores_watermark tests/test_work_pipeline.py::test_pipeline_threads_broad_to_collector tests/test_work_cli.py::test_work_run_broad_flag_threads_through -v`
Expected: FAIL — `collect_work()`/`run_work_pipeline()` got an unexpected keyword `broad` (and the CLI test: `seen.get("broad")` is `None`).

- [ ] **Step 3a: `collect_work` broad mode**

In `alfredo/work/collector.py`, add `broad: bool = False` to the signature and bypass the watermark when broad. Change the signature line:

```python
def collect_work(conn, *, token: str | None = None, http=slack._http,
                 now: datetime | None = None, seed_days: int = config.SEED_DAYS,
                 broad: bool = False) -> list[Candidate]:
```

Inside the loop, compute a single `use_wm` and use it in both branches (replace the existing `if ch["ext_id"] == MENTIONS_EXT_ID:` block's watermark logic):

```python
            wm = db.get_watermark(conn, ch["ext_id"])
            use_wm = (not broad) and wm and wm["last_ts"]   # broad re-reads from the seed floor
            if ch["ext_id"] == MENTIONS_EXT_ID:
                if use_wm:
                    # search.messages after: is day-exclusive; overlap one day back so a
                    # mention arriving later on the watermark's own calendar day isn't skipped.
                    wm_day = datetime.strptime(wm["last_ts"][:10], "%Y-%m-%d")
                    after_date = (wm_day - timedelta(days=1)).strftime("%Y-%m-%d")
                else:
                    after_date = seed_floor.strftime("%Y-%m-%d")
                out += slack.collect_slack_mentions(user_id=user_id, token=token, http=http,
                                                    after_date=after_date)
            else:
                oldest = (slack._rfc3339_to_epoch(wm["last_ts"]) if use_wm
                          else str(seed_floor.timestamp()))
                out += slack.collect_slack_history(ch["ext_id"], ch["name"], token=token, http=http,
                                                   oldest=oldest, self_user_id=user_id, names=names)
```

- [ ] **Step 3b: `run_work_pipeline` threads `broad`**

In `alfredo/work/pipeline.py`, add `broad: bool = False` to the signature and pass it to `collect_work`:

```python
def run_work_pipeline(conn, *, token=None, http=slack._http, run=None, now=None,
                      broad: bool = False) -> dict:
```

and the collect call:

```python
    cands = work_collector.collect_work(conn, token=token, http=http, now=now,
                                        seed_days=config.WORK_SEED_DAYS, broad=broad)
```

- [ ] **Step 3c: CLI `--broad`**

In `alfredo/cli.py`, add the flag to the `work run` parser `pwr` (next to `--no-notify`):

```python
    pwr.add_argument("--broad", action="store_true",
                     help="re-lee la ventana incoming completa (ignora watermarks); 1×/día")
```

and thread it in `_cmd_work_run`:

```python
def _cmd_work_run(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    res = _run_work_pipeline(conn, broad=args.broad)
    print(f"candidatos={res['candidates']} items_nuevos={res['items']} "
          f"seguimientos={res['followups']} cerrados={res['followups_closed']}")
    return 0
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_collector.py tests/test_work_pipeline.py tests/test_work_cli.py -q`
Expected: PASS — the 3 new tests plus the existing ones (the existing `_cmd_work_run` path now passes `broad=False` by default; `_run_work_pipeline` forwards it; existing pipeline/cli tests unaffected).

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/collector.py alfredo/work/pipeline.py alfredo/cli.py \
        tests/test_work_collector.py tests/test_work_pipeline.py tests/test_work_cli.py
git commit -m "feat(work): --broad mode re-reads the incoming window ignoring watermarks"
```

---

### Task 3: Cadence scheduling artifacts (wrapper + plist templates)

**Files:**
- Create: `scripts/alfredo-work-cron.sh`
- Create: `scripts/com.ramiroaraujo.alfredo-work.plist`
- Create: `scripts/com.ramiroaraujo.alfredo-work-broad.plist`
- (No pytest; verified by `bash -n` + `plutil -lint`.)

**Interfaces:**
- Consumes: `alfredo work run` / `alfredo work run --broad` (Task 2).
- Produces: a work cron wrapper (loads `SLACK_BOT_TOKEN` from `~/.alfredo/work.env`, PATH fix, `mkdir`-lock, runs `python -m alfredo work run "$@"`, logs to `~/.alfredo/work-cron.log`) + two LaunchAgent templates that invoke it (recurring 09/13/17/20; broad 07:00 with `--broad`).

- [ ] **Step 1: Create the wrapper script**

Create `scripts/alfredo-work-cron.sh`:

```bash
#!/usr/bin/env bash
# Cadencia del work-track de Alfredo: corre `alfredo work run` (Slack -> classifier -> store).
# Lo invocan dos LaunchAgents:
#   com.ramiroaraujo.alfredo-work        (recurrente 09/13/17/20)  -> sin args (incremental)
#   com.ramiroaraujo.alfredo-work-broad  (07:00 1x/dia)            -> --broad (re-lee 7d)
# Pasa "$@" al CLI, asi el mismo wrapper sirve para ambos.
set -uo pipefail

# launchd arranca con PATH minimo; el pipeline llama claude por subprocess (/opt/homebrew/bin).
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# El token de Slack NO vive en el repo ni en el plist. Se carga de un archivo del
# usuario (chmod 600) que exporta SLACK_BOT_TOKEN; launchd no hereda el env de la shell.
SECRETS="$HOME/.alfredo/work.env"
[ -f "$SECRETS" ] && source "$SECRETS"

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
PY="$ALFREDO_DIR/.venv/bin/python"
LOG="$HOME/.alfredo/work-cron.log"
LOCKDIR="$HOME/.alfredo/work-cron.lock.d"

# Lock portable (macOS no trae flock): mkdir es atomico. Evita que la corrida broad
# larga choque con una recurrente. Caveat: un kill -9 deja el lock; el trap cubre
# salidas normales y SIGTERM (lo que manda launchd al descargar el agente).
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "[alfredo-work $(date -u +%FT%TZ)] otra corrida en progreso, salteando" >>"$LOG"
  exit 0
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

cd "$ALFREDO_DIR" || exit 1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* start" >>"$LOG"
"$PY" -m alfredo work run "$@" >>"$LOG" 2>&1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* done (exit $?)" >>"$LOG"
```

- [ ] **Step 2: Verify the wrapper parses**

Run: `bash -n scripts/alfredo-work-cron.sh && chmod +x scripts/alfredo-work-cron.sh && echo OK`
Expected: `OK` (no syntax error).

- [ ] **Step 3: Create the recurring plist template**

Create `scripts/com.ramiroaraujo.alfredo-work.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ramiroaraujo.alfredo-work</string>

    <!-- Pase incremental del work-track (incoming watermark-bounded + follow-up rescan). -->
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/ramiroaraujo/Development/alfredo/scripts/alfredo-work-cron.sh</string>
    </array>

    <!-- 4x/dia: 09, 13, 17, 20. launchd lo dispara al despertar si la Mac dormia. -->
    <key>StartCalendarInterval</key>
    <array>
        <dict><key>Hour</key><integer>9</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>13</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>17</integer><key>Minute</key><integer>0</integer></dict>
        <dict><key>Hour</key><integer>20</integer><key>Minute</key><integer>0</integer></dict>
    </array>

    <key>RunAtLoad</key>
    <false/>

    <key>StandardOutPath</key>
    <string>/Users/ramiroaraujo/.alfredo/work-cron.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/ramiroaraujo/.alfredo/work-cron.log</string>
</dict>
</plist>
```

- [ ] **Step 4: Create the broad plist template**

Create `scripts/com.ramiroaraujo.alfredo-work-broad.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ramiroaraujo.alfredo-work-broad</string>

    <!-- Re-evaluacion diaria: re-lee la ventana incoming completa (7d) ignorando watermarks. -->
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>/Users/ramiroaraujo/Development/alfredo/scripts/alfredo-work-cron.sh</string>
        <string>--broad</string>
    </array>

    <!-- 1x/dia a las 07:00, antes del primer pase recurrente. -->
    <key>StartCalendarInterval</key>
    <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>

    <key>RunAtLoad</key>
    <false/>

    <key>StandardOutPath</key>
    <string>/Users/ramiroaraujo/.alfredo/work-cron.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/ramiroaraujo/.alfredo/work-cron.log</string>
</dict>
</plist>
```

- [ ] **Step 5: Validate the plists and commit**

Run: `plutil -lint scripts/com.ramiroaraujo.alfredo-work.plist scripts/com.ramiroaraujo.alfredo-work-broad.plist`
Expected: both report `OK`.

```bash
git add scripts/alfredo-work-cron.sh scripts/com.ramiroaraujo.alfredo-work.plist \
        scripts/com.ramiroaraujo.alfredo-work-broad.plist
git commit -m "feat(work): cadence wrapper + LaunchAgent templates (recurring + daily broad)"
```

---

### Task 4: Full-suite regression + user-gated install/closeout (deliverable)

**Files:** none changed — verifies and installs.

**Interfaces:** none.

- [ ] **Step 1: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS — all v2-3 additions plus the pre-existing suite, confirming pagination tolerance, `broad` plumbing, and no regression to the personal flow or the recurring work path.

- [ ] **Step 2: Provision the runtime token file (user-gated)**

The cron wrapper needs `SLACK_BOT_TOKEN` in launchd's env. The USER creates a protected secret file (the plan never writes the token). With the token in the current shell env:

```bash
umask 077 && mkdir -p ~/.alfredo && printf 'export SLACK_BOT_TOKEN=%q\n' "$SLACK_BOT_TOKEN" > ~/.alfredo/work.env
chmod 600 ~/.alfredo/work.env
```

Expected: `~/.alfredo/work.env` exists, mode `600`, exporting the token. (It is outside the repo and git-ignored by location.)

- [ ] **Step 3: Dry-run the wrapper end to end**

```bash
bash /Users/ramiroaraujo/Development/alfredo/scripts/alfredo-work-cron.sh --broad
tail -5 ~/.alfredo/work-cron.log
```

Expected: the log shows `work run --broad start` … `done (exit 0)`; a real `alfredo work run --broad` executed (spends tokens, hits Slack). Confirms the wrapper's PATH/secret-file/lock all work under a non-login shell.

- [ ] **Step 4: Install the LaunchAgents (user-gated)**

```bash
cp scripts/com.ramiroaraujo.alfredo-work.plist scripts/com.ramiroaraujo.alfredo-work-broad.plist \
   ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.ramiroaraujo.alfredo-work.plist
launchctl load ~/Library/LaunchAgents/com.ramiroaraujo.alfredo-work-broad.plist
launchctl list | grep alfredo-work
```

Expected: both labels appear in `launchctl list`. They will fire at the scheduled hours (recurring 09/13/17/20; broad 07:00). To force a one-off check: `launchctl start com.ramiroaraujo.alfredo-work-broad`.

- [ ] **Step 5: No commit** (verification + install only). Report: suite result, the dry-run log lines, and the `launchctl list` confirmation.

---

## Self-Review

**Spec coverage** (against `docs/superpowers/specs/2026-06-23-alfredo-work-track-v2-design.md` §3.3 + the pinned broad-window clarification):
- Recurring pass = `alfredo work run` (incremental incoming + follow-up rescan) → already exists; scheduled 4×/day by the recurring LaunchAgent (Task 3). ✓
- Broad re-eval = `alfredo work run --broad` (re-reads the fixed 7-day incoming window from scratch + full follow-up rescan) → Task 2 (`broad` ignores watermarks; follow-ups already full rescan) + scheduled 1×/day (Task 3). ✓
- LaunchAgent mirroring `com.ramiroaraujo.wacli-sync` (`work run` at ~09/13/17/20h, `--broad` once daily ~07:00) → Task 3 (wrapper + 2 plist templates, same shape: `/bin/bash <wrapper>`, `StartCalendarInterval`, `RunAtLoad=false`, shared log). ✓
- Install/closeout user-gated → Task 4. ✓
- Pagination enhancement (the v2-2 100-match cap I flagged) → Task 1 (bounded `_search_all_pages`, both search callers). ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases". Every code step shows full code; shell/plist artifacts are complete; every command has an expected result.

**Type consistency:** `broad: bool = False` is identical across `collect_work` (Task 2), `run_work_pipeline` (Task 2), and the `fake_collect` signature in the pipeline test. `_search_all_pages(query, *, token, http, max_pages)` (Task 1) is consumed by both `search_sent_messages` and `collect_slack_mentions` with matching kwargs; both keep their original return shapes (raw matches list / `Candidate` list). The CLI passes `broad=args.broad` to `_run_work_pipeline(**kw)` → `run_work_pipeline(broad=...)`. The wrapper invokes `alfredo work run "$@"`, and the broad plist passes `--broad`, which maps to the `pwr` flag from Task 2.

**Known bounds (documented, not gaps):** (1) Pagination caps at `_SEARCH_MAX_PAGES=5` (500 matches) with a stderr log — deeper history isn't fetched. (2) `conversations.history` for incoming channels remains single-page (`limit=200`); paginating it is out of v2-3 scope (the flagged limitation was the `search.messages` cap, not history). (3) The `mkdir` lock can go stale on `kill -9` (not on normal exit or launchd's SIGTERM); a stale `~/.alfredo/work-cron.lock.d` would skip runs until removed.

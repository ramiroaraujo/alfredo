# Work track v2-2 — Follow-up Detection (`seguimiento`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Surface a new action-item class — **`seguimiento`** (follow-ups where Ramiro is *waiting on someone*): detect his own recent Slack asks that weren't adequately answered, create one open follow-up item per conversation with a clickable Slack permalink, and auto-close it when the counterparty finally replies.

**Architecture:** A second pass in the work pipeline, structurally separate from the incoming flow. It (1) finds Ramiro's recent sent messages via `search.messages from:<@user>`, (2) for each conversation fetches what came *after* his ask (`conversations.replies` for threads + `conversations.history(oldest=)` for top-level), (3) runs a **per-conversation** Opus classifier ("is he still awaiting a reply?"), and (4) upserts/reconciles `seguimiento` items through a **dedicated store path** that bypasses the `apply_verdicts` `SELF_SENDER` guard (which structurally forbids items from Ramiro's own messages). Follow-ups live on a synthetic `slack:followups` channel, keyed one-per-conversation, carrying `chat.getPermalink` as a clickable `ext_url`.

**Tech Stack:** Python 3.14, stdlib only (`urllib`, `concurrent.futures`, `tomllib`), SQLite, `claude -p` headless (Opus), pytest. No new dependencies.

## Global Constraints

- **No new dependencies.** stdlib only.
- **New item kind `seguimiento`** — a plain `items.kind` TEXT value; **no DDL change**.
- **Separate store path.** Follow-up items are written ONLY by `store.upsert_followups` / `store.reconcile_followups`. They MUST NOT go through `apply_verdicts` — its `SELF_SENDER` guard (`store.py:22`, skips `cand.sender == SELF_SENDER`) stays **untouched**, so the incoming pass still drops Ramiro's own messages.
- **Clickable `ext_url` is a hard requirement.** Every `seguimiento` item MUST carry `ext_url = chat.getPermalink(channel, <his ask's ts>)` — a deep link to that exact Slack message. `source_ref` is an internal dedup key only, never the link.
- **One open `seguimiento` per conversation.** Keyed by the synthetic followups channel id + the Slack conversation id (`source_ref = <slack_conversation_id>`). Re-asks update the same item; two asks in one DM collapse to one (accepted).
- **Reconcile to done.** Each run, an existing open `seguimiento` whose conversation is no longer in the awaiting set → `mark_item(done)`.
- **Bounded window.** Follow-up scan = `config.WORK_FOLLOWUP_DAYS` (14). No full-backlog sweep.
- **Opus + parallel.** The follow-up classifier runs on `config.WORK_CLASSIFIER_MODEL` and reuses the existing parallel/retry/skip-bad-chunk chunk runner.
- **Tokens from env only**, never persisted. **Tests 100% synthetic** — mocked HTTP + mocked `claude -p`; no real Slack ids/emails/tokens. (`U_TEST` etc. from the `work_db` fixture.)
- **Test command:** `.venv/bin/python -m pytest -q` (NO bare `python` — always `.venv/bin/python`; Python 3.14).
- **Personal flow untouched**: `classify` behavior, `apply_verdicts`, the personal pipeline, Sonnet default — all unchanged.

---

## File Structure

- `alfredo/classifier.py` — extract a reusable `run_chunks(...)` (the parallel/retry/skip core) so the follow-up classifier reuses it; `classify` becomes a thin wrapper. (Modify — Task 1.)
- `alfredo/sources/slack.py` — add `FOLLOWUPS_EXT_ID`, `search_sent_messages`, `fetch_conversation_tail`, `get_permalink`. (Modify — Task 2.)
- `alfredo/work/followup.py` — NEW. `FollowupUnit`, `collect_followups` (Task 3); `FollowupVerdict`, `classify_followups` (Task 4).
- `alfredo/classifier_followup_prompt.md` — NEW. Per-conversation awaiting-reply rubric (Task 4).
- `alfredo/store.py` — add `upsert_followups`, `reconcile_followups`. (Modify — Task 5.)
- `alfredo/work/pipeline.py` — add the follow-up pass; `alfredo/cli.py` — print follow-up counts. (Modify — Task 6.)
- Tests: `tests/test_classifier.py`, `tests/test_slack_source.py`, `tests/test_work_followup.py` (NEW), `tests/test_work_store_followups.py` (NEW), `tests/test_work_pipeline.py`.

---

### Task 1: Extract reusable `run_chunks` in the classifier

**Files:**
- Modify: `alfredo/classifier.py` (`classify` body → `run_chunks`; extract `_rows_to_verdicts`; add `map_rows` param to `_classify_chunk`)
- Test: `tests/test_classifier.py` (append)

**Interfaces:**
- Consumes: existing `build_prompt`, `parse_result`, `_CLASSIFY_*` constants, `ThreadPoolExecutor`.
- Produces:
  - `classifier.run_chunks(cands, *, today, dismissed_hints=(), run=run_cmd, prompt_path=_PROMPT, context=None, model=None, map_rows) -> list` — chunk + parallel (cap 8, order-stable) + retry/skip-bad-chunk, applying `map_rows(rows: list[dict]) -> list` to each chunk's parsed rows. Real `is_error` still raises `ClassifierError`.
  - `classifier._rows_to_verdicts(rows: list[dict]) -> list[Verdict]` — the existing row→`Verdict` mapping, extracted verbatim.
  - `classify(...)` unchanged in behavior — now `return run_chunks(..., map_rows=_rows_to_verdicts)`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_classifier.py`:

```python
def test_run_chunks_applies_custom_mapper_in_order():
    # run_chunks reuses the chunk/parallel/retry core but maps rows with a caller-supplied fn.
    import json, re
    def run(args, **kw):
        refs = re.findall(r"\[(M\d+)\]", args[2])
        rows = [{"ref": r, "awaiting": True} for r in refs]
        return json.dumps({"is_error": False, "result": json.dumps(rows)})
    def map_rows(rows):
        return [(r["ref"], r["awaiting"]) for r in rows]
    cands = [_cand(f"M{i}", "x") for i in range(120)]   # 3 chunks
    out = classifier.run_chunks(cands, today="2026-06-21", run=run,
                                prompt_path=classifier._PROMPT, map_rows=map_rows)
    assert out == [(f"M{i}", True) for i in range(120)]   # order preserved across chunks


def test_run_chunks_still_raises_on_error_envelope():
    def run(args, **kw):
        return '{"is_error": true, "result": "Credit balance is too low"}'
    import pytest
    with pytest.raises(classifier.ClassifierError):
        classifier.run_chunks([_cand("M1", "x")], today="2026-06-21", run=run,
                              prompt_path=classifier._PROMPT, map_rows=lambda rows: rows)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_classifier.py::test_run_chunks_applies_custom_mapper_in_order -v`
Expected: FAIL — `AttributeError: module 'alfredo.classifier' has no attribute 'run_chunks'`.

- [ ] **Step 3: Refactor — extract the mapper and the runner**

In `alfredo/classifier.py`:

1. Extract the current row→Verdict loop (the body after `rows` is parsed in `_classify_chunk`) into a module-level function:

```python
def _rows_to_verdicts(rows: list[dict]) -> list["Verdict"]:
    verdicts: list[Verdict] = []
    for r in rows:
        kind = r.get("kind", "dudoso")
        status = _STATUS.get(kind)
        if status is None:  # 'ruido' → descartar
            continue
        urgency = (r.get("urgency") or "none").lower()
        if urgency not in ("none", "low", "medium", "high"):
            urgency = "none"
        verdicts.append(Verdict(
            source_ref=r["ref"], kind=kind, status=status,
            title=r.get("title") or "(sin título)", detail=r.get("detail"),
            due_date=r.get("due_date"), due_time=r.get("due_time"),
            location=r.get("location"), amount=r.get("amount"), who=r.get("who"),
            confidence=float(r.get("confidence") or 0.0),
            agent_question=r.get("agent_question"), urgency=urgency))
    return verdicts
```

2. Add `map_rows` to `_classify_chunk` and use it instead of the inline loop. Its signature becomes:

```python
def _classify_chunk(
    cands: list[Candidate], *, today: str, dismissed_hints, run: Runner,
    prompt_path: Path = _PROMPT, context: dict | None = None,
    model: str | None = None, map_rows=_rows_to_verdicts,
) -> list:
```

Keep the existing prompt-build + `args` + retry/`is_error`/skip-bad-chunk block exactly as-is, but replace the final `verdicts: list[Verdict] = [] ... return verdicts` block with:

```python
    return map_rows(rows)
```

(So a bad chunk still `return []` after exhausting retries; a real `is_error` still raises; otherwise the parsed `rows` go through `map_rows`.)

3. Rename the parallel wrapper to `run_chunks` and add `map_rows`; make `classify` a thin wrapper:

```python
def run_chunks(
    cands: list[Candidate], *, today: str, dismissed_hints=(), run: Runner = run_cmd,
    prompt_path: Path = _PROMPT, context: dict | None = None, model: str | None = None,
    map_rows=_rows_to_verdicts,
) -> list:
    """Chunk + parallel (cap _CLASSIFY_CONCURRENCY, order-stable) + retry/skip-bad-chunk;
    each chunk's parsed rows go through map_rows. A real is_error raises ClassifierError."""
    chunks = [cands[i:i + CHUNK_SIZE] for i in range(0, len(cands), CHUNK_SIZE)]
    if not chunks:
        return []

    def work(chunk):
        return _classify_chunk(chunk, today=today, dismissed_hints=dismissed_hints, run=run,
                               prompt_path=prompt_path, context=context, model=model,
                               map_rows=map_rows)

    if len(chunks) == 1:
        return work(chunks[0])
    out: list = []
    with ThreadPoolExecutor(max_workers=min(_CLASSIFY_CONCURRENCY, len(chunks))) as ex:
        for chunk_out in ex.map(work, chunks):
            out += chunk_out
    return out


def classify(
    cands: list[Candidate], *, today: str, dismissed_hints=(), run: Runner = run_cmd,
    prompt_path: Path = _PROMPT, context: dict | None = None, model: str | None = None,
) -> list[Verdict]:
    return run_chunks(cands, today=today, dismissed_hints=dismissed_hints, run=run,
                      prompt_path=prompt_path, context=context, model=model,
                      map_rows=_rows_to_verdicts)
```

- [ ] **Step 4: Run the full classifier suite**

Run: `.venv/bin/python -m pytest tests/test_classifier.py -q`
Expected: PASS — every pre-existing classifier test (chunking count, retry, skip-bad-chunk, empty-result, error-envelope, urgency, model-passthrough, order) stays green, proving `classify` behavior is unchanged; the two new `run_chunks` tests pass.

- [ ] **Step 5: Commit**

```bash
git add alfredo/classifier.py tests/test_classifier.py
git commit -m "refactor(classifier): extract reusable run_chunks(map_rows) core"
```

---

### Task 2: Slack primitives for follow-ups

**Files:**
- Modify: `alfredo/sources/slack.py` (add constant + 3 functions)
- Test: `tests/test_slack_source.py` (append)

**Interfaces:**
- Consumes: `slack_call`, `_http`, `SLACK` patterns (existing).
- Produces (all in `alfredo/sources/slack.py`):
  - `FOLLOWUPS_EXT_ID = "slack:followups"` (constant).
  - `search_sent_messages(*, user_id: str, token, http=_http, after_date: str | None) -> list[dict]` — Ramiro's own recent messages via `search.messages query="from:<@{user_id}> after:{after_date}"`; returns the raw `matches` list (each match has `ts`, `text`, `channel.id`, `channel.name`).
  - `fetch_conversation_tail(channel: str, ask_ts: str, *, token, http=_http) -> list[dict]` — messages that came AFTER `ask_ts` in that conversation: thread replies (`conversations.replies(channel, ts=ask_ts)`, tolerated if it errors) + top-level messages (`conversations.history(channel, oldest=ask_ts)`), excluding `ask_ts` itself and `subtype` noise, deduped by `ts`, oldest-first.
  - `get_permalink(channel: str, message_ts: str, *, token, http=_http) -> str` — `chat.getPermalink` → returns `data["permalink"]`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_slack_source.py`:

```python
def test_search_sent_messages_builds_from_query():
    http = fake_http({"search.messages": {"ok": True, "messages": {"matches": [
        {"ts": "1718900100.000200", "text": "did you get compliance approval?",
         "channel": {"id": "C9", "name": "eng"}}]}}})
    out = slack.search_sent_messages(user_id="U_TEST", token="t", http=http,
                                     after_date="2024-06-07")
    assert out[0]["channel"]["id"] == "C9"
    q = http.calls[0][1]["query"]
    assert "from:<@U_TEST>" in q and "after:2024-06-07" in q


def test_fetch_conversation_tail_merges_thread_and_history_after_ask():
    # replies returns the thread (his ask + one reply); history returns a later top-level msg.
    def http(method, params, token):
        if method == "conversations.replies":
            return {"ok": True, "messages": [
                {"ts": "1718900100.000200", "user": "U_TEST", "text": "ping?"},
                {"ts": "1718900150.000300", "user": "U_BOB", "text": "looking"}]}
        if method == "conversations.history":
            return {"ok": True, "messages": [   # history is newest-first
                {"ts": "1718900200.000400", "user": "U_BOB", "text": "done"}]}
        raise AssertionError(method)
    tail = slack.fetch_conversation_tail("C9", "1718900100.000200", token="t", http=http)
    texts = [m["text"] for m in tail]
    assert "ping?" not in texts                 # his ask excluded
    assert texts == ["looking", "done"]          # thread reply then later top-level, oldest-first


def test_fetch_conversation_tail_tolerates_no_thread():
    # A non-threaded message: conversations.replies errors (thread_not_found) → ignored;
    # only history tail is used.
    def http(method, params, token):
        if method == "conversations.replies":
            return {"ok": False, "error": "thread_not_found"}
        if method == "conversations.history":
            return {"ok": True, "messages": [{"ts": "1718900200.0", "user": "U_BOB", "text": "ok"}]}
        raise AssertionError(method)
    tail = slack.fetch_conversation_tail("D1", "1718900100.0", token="t", http=http)
    assert [m["text"] for m in tail] == ["ok"]


def test_get_permalink_returns_url():
    http = fake_http({"chat.getPermalink": {"ok": True,
        "permalink": "https://x.slack.com/archives/C9/p1718900100000200"}})
    url = slack.get_permalink("C9", "1718900100.000200", token="t", http=http)
    assert url == "https://x.slack.com/archives/C9/p1718900100000200"
    assert http.calls[0][1] == {"channel": "C9", "message_ts": "1718900100.000200"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -k "sent_messages or conversation_tail or permalink" -v`
Expected: FAIL — `AttributeError: module 'alfredo.sources.slack' has no attribute 'search_sent_messages'`.

- [ ] **Step 3: Implement the primitives**

In `alfredo/sources/slack.py`, add the constant near `MENTIONS_EXT_ID` (`slack.py:17`):

```python
FOLLOWUPS_EXT_ID = "slack:followups"
```

Add the three functions (place after `collect_slack_mentions`):

```python
def search_sent_messages(*, user_id: str, token, http=_http,
                         after_date: str | None) -> list[dict]:
    """Mensajes propios recientes de Ramiro (para detectar asks sin responder)."""
    query = f"from:<@{user_id}>"
    if after_date:
        query += f" after:{after_date}"
    data = slack_call("search.messages", {"query": query, "count": 100, "sort": "timestamp"},
                      token=token, http=http)
    return ((data.get("messages") or {}).get("matches")) or []


def fetch_conversation_tail(channel: str, ask_ts: str, *, token, http=_http) -> list[dict]:
    """Lo que vino DESPUÉS del ask de Ramiro: respuestas de hilo (si arrancó un thread)
    + mensajes top-level posteriores. Excluye su propio ask y subtypes; dedup por ts; oldest-first."""
    seen, tail = set(), []
    try:
        replies = slack_call("conversations.replies", {"channel": channel, "ts": ask_ts,
                             "limit": 200}, token=token, http=http).get("messages") or []
    except SlackError:
        replies = []                       # mensaje sin hilo → thread_not_found, etc.
    for m in replies:
        ts = m.get("ts")
        if ts and ts != ask_ts and not m.get("subtype") and ts not in seen:
            seen.add(ts); tail.append(m)
    hist = slack_call("conversations.history", {"channel": channel, "oldest": ask_ts,
                      "limit": 200}, token=token, http=http).get("messages") or []
    for m in reversed(hist):               # history es newest-first
        ts = m.get("ts")
        if ts and ts != ask_ts and not m.get("subtype") and ts not in seen:
            seen.add(ts); tail.append(m)
    return tail


def get_permalink(channel: str, message_ts: str, *, token, http=_http) -> str:
    """Deep link clickeable al mensaje exacto (chat.getPermalink)."""
    data = slack_call("chat.getPermalink", {"channel": channel, "message_ts": message_ts},
                      token=token, http=http)
    return data["permalink"]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_slack_source.py -q`
Expected: PASS (4 new tests green, existing slack tests unaffected).

- [ ] **Step 5: Commit**

```bash
git add alfredo/sources/slack.py tests/test_slack_source.py
git commit -m "feat(slack): follow-up primitives (search_sent, conversation_tail, permalink)"
```

---

### Task 3: Follow-up collector (`FollowupUnit` + `collect_followups`)

**Files:**
- Create: `alfredo/work/followup.py`
- Test: `tests/test_work_followup.py`

**Interfaces:**
- Consumes: `slack.search_sent_messages`, `slack.fetch_conversation_tail`, `slack.get_permalink`, `slack._user_name`, `slack._ts_to_rfc3339`, `config.WORK_FOLLOWUP_DAYS`, `config.work_slack_user_id`, `config.SLACK_TOKEN_ENV`, `base.SELF_SENDER`.
- Produces (in `alfredo/work/followup.py`):
  - `@dataclass FollowupUnit` with fields: `channel_id: str`, `channel_name: str`, `conv_key: str`, `ask_ts: str`, `ask_text: str`, `transcript: str`, `permalink: str`.
  - `collect_followups(conn, *, token: str | None = None, http=slack._http, now=None, followup_days: int = config.WORK_FOLLOWUP_DAYS) -> list[FollowupUnit]` — searches his messages in the window, groups by Slack conversation id (one unit per conversation, anchored on his *latest* message there), fetches the tail, builds a `Ramiro: …\n<who>: …` transcript and the permalink. `conv_key = channel_id` (the Slack conversation id).

- [ ] **Step 1: Write the failing test**

Create `tests/test_work_followup.py`:

```python
from datetime import datetime, timezone

from alfredo.work import followup
from alfredo.work.context import work_conn


def _http(method, params, token):
    if method == "search.messages":
        return {"ok": True, "messages": {"matches": [
            {"ts": "1718900100.000200", "text": "did you get compliance approval?",
             "channel": {"id": "C9", "name": "eng"}}]}}
    if method == "conversations.replies":
        return {"ok": False, "error": "thread_not_found"}
    if method == "conversations.history":
        return {"ok": True, "messages": [
            {"ts": "1718900300.000100", "user": "U_BOB", "text": "Perfect"}]}
    if method == "users.info":
        return {"ok": True, "user": {"real_name": "Toni"}}
    if method == "chat.getPermalink":
        return {"ok": True, "permalink": "https://x.slack.com/archives/C9/p1718900100000200"}
    raise AssertionError(method)


def test_collect_followups_builds_unit_with_transcript_and_permalink(work_db):
    conn = work_conn()
    units = followup.collect_followups(
        conn, token="t", http=_http, now=datetime(2024, 6, 21, tzinfo=timezone.utc))
    assert len(units) == 1
    u = units[0]
    assert u.conv_key == "C9"
    assert u.ask_text == "did you get compliance approval?"
    assert u.permalink.endswith("p1718900100000200")
    assert u.transcript.startswith("Ramiro: did you get compliance approval?")
    assert "Toni: Perfect" in u.transcript     # counterparty reply resolved to a name
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_work_followup.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'alfredo.work.followup'`.

- [ ] **Step 3: Implement the collector**

Create `alfredo/work/followup.py`:

```python
"""Follow-up (awaiting-reply) detection: Ramiro's own unanswered Slack asks."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from alfredo import config
from alfredo.sources import slack
from alfredo.sources.base import SELF_SENDER


@dataclass
class FollowupUnit:
    channel_id: str       # Slack conversation id (DM/mpim/channel)
    channel_name: str
    conv_key: str         # dedup key = channel_id (one follow-up per conversation)
    ask_ts: str           # epoch ts of his most-recent ask in this conversation
    ask_text: str
    transcript: str       # "Ramiro: <ask>\n<who>: <reply>\n..."
    permalink: str        # chat.getPermalink of his ask (clickable ext_url)


def collect_followups(conn, *, token: str | None = None, http=slack._http,
                      now: datetime | None = None,
                      followup_days: int = config.WORK_FOLLOWUP_DAYS) -> list[FollowupUnit]:
    token = token or os.environ[config.SLACK_TOKEN_ENV]
    now = now or datetime.now(timezone.utc)
    after_date = (now - timedelta(days=followup_days)).strftime("%Y-%m-%d")
    user_id = config.work_slack_user_id()

    matches = slack.search_sent_messages(user_id=user_id, token=token, http=http,
                                         after_date=after_date)
    # Group by conversation; keep his LATEST message per conversation as the ask anchor.
    latest: dict[str, dict] = {}
    for m in matches:
        chan = (m.get("channel") or {})
        cid = chan.get("id")
        text = (m.get("text") or "").strip()
        ts = m.get("ts")
        if not cid or not ts or not text:
            continue
        if cid not in latest or ts > latest[cid]["ts"]:
            latest[cid] = {"ts": ts, "text": text, "name": chan.get("name") or cid}

    names: dict = {}
    units: list[FollowupUnit] = []
    for cid, ask in latest.items():
        tail = slack.fetch_conversation_tail(cid, ask["ts"], token=token, http=http)
        lines = [f"Ramiro: {ask['text']}"]
        for m in tail:
            who = (SELF_SENDER if m.get("user") == user_id
                   else slack._user_name(m.get("user"), token=token, http=http, cache=names))
            txt = (m.get("text") or "").strip()
            if txt:
                lines.append(f"{who}: {txt}")
        permalink = slack.get_permalink(cid, ask["ts"], token=token, http=http)
        units.append(FollowupUnit(
            channel_id=cid, channel_name=ask["name"], conv_key=cid,
            ask_ts=ask["ts"], ask_text=ask["text"],
            transcript="\n".join(lines), permalink=permalink))
    return units
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_work_followup.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/followup.py tests/test_work_followup.py
git commit -m "feat(work): follow-up collector (search my asks → per-conversation units)"
```

---

### Task 4: Follow-up classifier (`FollowupVerdict` + `classify_followups` + prompt)

**Files:**
- Create: `alfredo/classifier_followup_prompt.md`
- Modify: `alfredo/work/followup.py` (add `FollowupVerdict`, `_rows_to_followups`, `classify_followups`, `FOLLOWUP_PROMPT`)
- Test: `tests/test_work_followup.py` (append)

**Interfaces:**
- Consumes: `classifier.run_chunks` (Task 1), `classifier._ts`... no; `slack._ts_to_rfc3339`, `base.Candidate`, `base.SELF_SENDER`, `work.context.WORK_CONTEXT`, `config.WORK_CLASSIFIER_MODEL`, `shell.run_cmd`.
- Produces (in `alfredo/work/followup.py`):
  - `@dataclass FollowupVerdict` with fields: `conv_key: str`, `awaiting: bool`, `who: str | None`, `topic: str | None`, `urgency: str`, `reason: str | None`.
  - `classify_followups(units: list[FollowupUnit], *, today: str, run=run_cmd, model: str | None = None) -> list[FollowupVerdict]` — renders each unit's transcript as a synthetic `Candidate` (ref = `conv_key`), runs `classifier.run_chunks` with the follow-up prompt + `{"WORK_CONTEXT": WORK_CONTEXT}` + `_rows_to_followups` mapper.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_work_followup.py`:

```python
import json
from alfredo.work.followup import FollowupUnit


def _unit(conv_key, transcript):
    return FollowupUnit(channel_id=conv_key, channel_name="eng", conv_key=conv_key,
                        ask_ts="1718900100.000200", ask_text="ask", transcript=transcript,
                        permalink="https://x/p1")


def test_classify_followups_maps_awaiting_rows():
    def run(args, **kw):
        return json.dumps({"is_error": False, "result": json.dumps([
            {"ref": "C9", "awaiting": True, "who": "Toni", "topic": "compliance approval",
             "urgency": "high", "reason": "non-answer 'Perfect'"}])})
    out = followup.classify_followups([_unit("C9", "Ramiro: ask\nToni: Perfect")],
                                      today="2026-06-21", run=run)
    assert len(out) == 1
    v = out[0]
    assert v.conv_key == "C9" and v.awaiting is True
    assert v.who == "Toni" and v.topic == "compliance approval" and v.urgency == "high"


def test_classify_followups_normalizes_bad_urgency_and_false():
    def run(args, **kw):
        return json.dumps({"is_error": False, "result": json.dumps([
            {"ref": "D1", "awaiting": False, "who": None, "topic": None,
             "urgency": "URGENT", "reason": "answered"}])})
    out = followup.classify_followups([_unit("D1", "Ramiro: ask\nBob: here is the answer")],
                                      today="2026-06-21", run=run)
    assert out[0].awaiting is False and out[0].urgency == "none"   # bad urgency → none
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_followup.py -k classify_followups -v`
Expected: FAIL — `AttributeError: module 'alfredo.work.followup' has no attribute 'classify_followups'`.

- [ ] **Step 3a: Create the follow-up prompt**

Create `alfredo/classifier_followup_prompt.md`:

```markdown
{{WORK_CONTEXT}}

Today is {{TODAY}}. Each item below is ONE Slack conversation. The first line is Ramiro's own
message (his ask); the lines after it are what other people said afterwards (or nothing).
Decide whether Ramiro is STILL WAITING on a reply/delivery he needs — i.e. he should follow up.

Return a JSON array. Per conversation output an object:
{"ref": "<the [ref] in brackets>", "awaiting": true|false,
 "who": "<who he is waiting on, or null>", "topic": "<short noun phrase of the ask, or null>",
 "urgency": "none|low|medium|high", "reason": "<one short line, or null>"}

Rubric:
- awaiting=true: his message was a real ask/request and it was NOT adequately answered or delivered.
  A non-answer ("Perfect", "ok", "thanks"), a topic-change, or no reply at all all count as awaiting.
- awaiting=false: someone actually answered/delivered it, OR his message was not really an ask
  (social chatter, an FYI, a reply that closes the loop, his own acknowledgement).
- urgency grows with how long it has gone unanswered: compare Today to the conversation's date.
  Days old → low; about a week → medium; well over a week or clearly blocking → high. Fresh → none/low.
- "who" is the person/people he is waiting on. "topic" is what the follow-up is about.

Messages:
{{MESSAGES}}

Return ONLY the JSON array.
```

- [ ] **Step 3b: Implement the classifier in `alfredo/work/followup.py`**

Add imports at the top of `alfredo/work/followup.py`:

```python
from pathlib import Path

from alfredo import classifier
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate
from alfredo.work.context import WORK_CONTEXT

FOLLOWUP_PROMPT = Path(__file__).parent.parent / "classifier_followup_prompt.md"
```

Add the verdict type, mapper, and classify function:

```python
@dataclass
class FollowupVerdict:
    conv_key: str
    awaiting: bool
    who: str | None
    topic: str | None
    urgency: str
    reason: str | None


def _rows_to_followups(rows: list[dict]) -> list["FollowupVerdict"]:
    out: list[FollowupVerdict] = []
    for r in rows:
        urgency = (r.get("urgency") or "none").lower()
        if urgency not in ("none", "low", "medium", "high"):
            urgency = "none"
        out.append(FollowupVerdict(
            conv_key=r["ref"], awaiting=bool(r.get("awaiting")),
            who=r.get("who"), topic=r.get("topic"), urgency=urgency, reason=r.get("reason")))
    return out


def classify_followups(units: list[FollowupUnit], *, today: str, run=run_cmd,
                       model: str | None = None) -> list[FollowupVerdict]:
    cands = [Candidate.from_text(
        channel_kind="slack", channel_ext_id=u.channel_id, channel_name=u.channel_name,
        source_ref=u.conv_key, sender=SELF_SENDER, ts=slack._ts_to_rfc3339(u.ask_ts),
        text=u.transcript) for u in units]
    return classifier.run_chunks(cands, today=today, dismissed_hints=(), run=run,
                                 prompt_path=FOLLOWUP_PROMPT,
                                 context={"WORK_CONTEXT": WORK_CONTEXT}, model=model,
                                 map_rows=_rows_to_followups)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_followup.py -q`
Expected: PASS (collector + classifier tests green).

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/followup.py alfredo/classifier_followup_prompt.md tests/test_work_followup.py
git commit -m "feat(work): per-conversation follow-up classifier (awaiting-reply, opus)"
```

---

### Task 5: Store path — `upsert_followups` + `reconcile_followups`

**Files:**
- Modify: `alfredo/store.py` (add two functions; import `db` + `slack` are already available? see step 3)
- Test: `tests/test_work_store_followups.py`

**Interfaces:**
- Consumes: `db.upsert_channel`, `db.get_channel_by_ext`, `slack.FOLLOWUPS_EXT_ID`, `store.mark_item` (existing), `slack._ts_to_rfc3339`, `work.followup.FollowupUnit`/`FollowupVerdict`.
- Produces (in `alfredo/store.py`):
  - `upsert_followups(conn, units, verdicts) -> dict` — ensures the `slack:followups` channel (kind `slack`, tier `core`), then for each `FollowupVerdict` with `awaiting=True` upserts ONE open `seguimiento` item keyed `UNIQUE(channel_id=followups_channel, source_ref=conv_key)`. Sets `title="Follow up with <who> re: <topic>"`, `who`, `urgency`, `ext_url=unit.permalink`, `ext_status='awaiting'`, `source_ref=conv_key`, `source_ts=<rfc3339 of ask_ts>`, `source_excerpt=unit.ask_text`. On conflict it re-opens (`status='open'`) and refreshes those fields. Returns `{"upserted": n}`.
  - `reconcile_followups(conn, awaiting_keys: set[str]) -> int` — every open `seguimiento` on the followups channel whose `source_ref` is NOT in `awaiting_keys` → `mark_item(done)`. Returns the count closed.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_work_store_followups.py`:

```python
from alfredo import db, store
from alfredo.sources import slack
from alfredo.work.context import work_conn
from alfredo.work.followup import FollowupUnit, FollowupVerdict


def _unit(conv_key, who_text="ask", permalink="https://x/p1"):
    return FollowupUnit(channel_id=conv_key, channel_name="eng", conv_key=conv_key,
                        ask_ts="1718900100.000200", ask_text=who_text,
                        transcript="t", permalink=permalink)


def _v(conv_key, awaiting, who="Toni", topic="approval", urgency="high"):
    return FollowupVerdict(conv_key=conv_key, awaiting=awaiting, who=who, topic=topic,
                           urgency=urgency, reason="r")


def test_upsert_followups_creates_open_seguimiento_with_link(work_db):
    conn = work_conn()
    res = store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])
    assert res["upserted"] == 1
    row = conn.execute("SELECT kind, status, title, who, urgency, ext_url, source_ref "
                       "FROM items").fetchone()
    assert row["kind"] == "seguimiento" and row["status"] == "open"
    assert row["title"] == "Follow up with Toni re: approval"
    assert row["who"] == "Toni" and row["urgency"] == "high"
    assert row["ext_url"] == "https://x/p1" and row["source_ref"] == "C9"


def test_upsert_followups_is_idempotent_one_per_conversation(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9", permalink="https://x/p1")], [_v("C9", True)])
    store.upsert_followups(conn, [_unit("C9", permalink="https://x/p2")],
                           [_v("C9", True, urgency="medium")])
    rows = conn.execute("SELECT urgency, ext_url FROM items WHERE source_ref='C9'").fetchall()
    assert len(rows) == 1                      # one per conversation
    assert rows[0]["urgency"] == "medium" and rows[0]["ext_url"] == "https://x/p2"   # refreshed


def test_upsert_skips_non_awaiting(work_db):
    conn = work_conn()
    res = store.upsert_followups(conn, [_unit("D1")], [_v("D1", False)])
    assert res["upserted"] == 0
    assert conn.execute("SELECT count(*) c FROM items").fetchone()["c"] == 0


def test_reconcile_closes_followups_no_longer_awaiting(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9"), _unit("D1")], [_v("C9", True), _v("D1", True)])
    closed = store.reconcile_followups(conn, awaiting_keys={"C9"})    # D1 answered now
    assert closed == 1
    statuses = dict(conn.execute("SELECT source_ref, status FROM items").fetchall())
    assert statuses["C9"] == "open" and statuses["D1"] == "done"


def test_reconcile_reopen_then_close_cycle(work_db):
    conn = work_conn()
    store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])
    store.reconcile_followups(conn, awaiting_keys=set())             # answered → done
    assert conn.execute("SELECT status FROM items WHERE source_ref='C9'").fetchone()[0] == "done"
    store.upsert_followups(conn, [_unit("C9")], [_v("C9", True)])    # he re-asks → re-open
    assert conn.execute("SELECT status FROM items WHERE source_ref='C9'").fetchone()[0] == "open"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_store_followups.py -v`
Expected: FAIL — `AttributeError: module 'alfredo.store' has no attribute 'upsert_followups'`.

- [ ] **Step 3: Implement the store path**

At the top of `alfredo/store.py`, ensure these imports exist (add any missing — `db` is used elsewhere in store, `slack` may be new):

```python
from alfredo import db
from alfredo.sources import slack
```

Add the two functions (place after `mark_item`):

```python
def _ensure_followups_channel(conn) -> int:
    return db.upsert_channel(conn, kind="slack", ext_id=slack.FOLLOWUPS_EXT_ID,
                             name="@followups", tier="core")


def upsert_followups(conn, units, verdicts) -> dict:
    """Crea/actualiza un item 'seguimiento' abierto por conversación en awaiting.
    Path separado de apply_verdicts: NO pasa por el guard SELF_SENDER (a propósito
    crea items desde los propios mensajes de Ramiro). ext_url = permalink clickeable."""
    by_key = {u.conv_key: u for u in units}
    chan_id = _ensure_followups_channel(conn)
    upserted = 0
    for v in verdicts:
        if not v.awaiting:
            continue
        u = by_key.get(v.conv_key)
        if u is None:
            continue
        title = f"Follow up with {v.who or '?'} re: {v.topic or u.ask_text}"
        conn.execute(
            """INSERT INTO items
               (channel_id, kind, status, title, detail, due_date, due_time, location,
                amount, who, confidence, agent_question, source_ref, source_excerpt,
                urgency, source_ts, ext_status, ext_url)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(channel_id, source_ref) DO UPDATE SET
                 status='open', title=excluded.title, who=excluded.who,
                 urgency=excluded.urgency, source_excerpt=excluded.source_excerpt,
                 source_ts=excluded.source_ts, ext_url=excluded.ext_url,
                 ext_status='awaiting', updated_at=datetime('now')""",
            (chan_id, "seguimiento", "open", title, v.reason, None, None, None, None,
             v.who, 1.0, None, v.conv_key, u.ask_text, v.urgency,
             slack._ts_to_rfc3339(u.ask_ts), "awaiting", u.permalink))
        upserted += 1
    conn.commit()
    return {"upserted": upserted}


def reconcile_followups(conn, awaiting_keys: set) -> int:
    """Items seguimiento abiertos cuya conversación ya no está en awaiting → done
    (el otro respondió o el ask se cayó). Patrón reconcile estilo ClickUp."""
    chan = db.get_channel_by_ext(conn, slack.FOLLOWUPS_EXT_ID)
    if chan is None:
        return 0
    closed = 0
    for row in conn.execute(
            "SELECT id, source_ref FROM items "
            "WHERE channel_id=? AND kind='seguimiento' AND status='open'",
            (chan["id"],)).fetchall():
        if row["source_ref"] not in awaiting_keys:
            mark_item(conn, row["id"], "done")
            closed += 1
    return closed
```

(Note: `mark_item` already commits and writes a `decisions` audit row.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_store_followups.py -q`
Expected: PASS (5 tests green).

- [ ] **Step 5: Commit**

```bash
git add alfredo/store.py tests/test_work_store_followups.py
git commit -m "feat(work): seguimiento store path (upsert + reconcile, clickable ext_url)"
```

---

### Task 6: Wire the follow-up pass into the work pipeline

**Files:**
- Modify: `alfredo/work/pipeline.py` (add the follow-up pass), `alfredo/cli.py` (`_cmd_work_run` prints follow-up counts)
- Test: `tests/test_work_pipeline.py` (append)

**Interfaces:**
- Consumes: `work.followup.collect_followups`, `work.followup.classify_followups`, `store.upsert_followups`, `store.reconcile_followups`, `config.WORK_FOLLOWUP_DAYS`, `config.WORK_CLASSIFIER_MODEL`.
- Produces: `run_work_pipeline` runs the incoming pass (unchanged) then a guarded follow-up pass; its return dict gains `"followups"` (open count) and `"followups_closed"`. `_cmd_work_run` prints them.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_work_pipeline.py`:

```python
def test_pipeline_runs_followup_pass(work_db, monkeypatch):
    # The pipeline must run the follow-up pass after the incoming pass and persist a
    # seguimiento item + report counts. Both passes' collaborators are intercepted.
    from alfredo.work import pipeline, followup
    from alfredo.work.followup import FollowupUnit, FollowupVerdict

    monkeypatch.setattr(pipeline.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.classifier, "classify", lambda *a, **k: [])

    unit = FollowupUnit(channel_id="C9", channel_name="eng", conv_key="C9",
                        ask_ts="1718900100.000200", ask_text="approval?",
                        transcript="t", permalink="https://x/p1")
    monkeypatch.setattr(pipeline.followup, "collect_followups", lambda *a, **k: [unit])
    monkeypatch.setattr(pipeline.followup, "classify_followups",
                        lambda *a, **k: [FollowupVerdict("C9", True, "Toni", "approval",
                                                         "high", "no reply")])

    conn = pipeline_work_conn()
    res = pipeline.run_work_pipeline(conn, token="t", run=lambda *a, **k: "")
    assert res["followups"] == 1
    row = conn.execute("SELECT kind, status, ext_url FROM items "
                       "WHERE kind='seguimiento'").fetchone()
    assert row["status"] == "open" and row["ext_url"] == "https://x/p1"


def pipeline_work_conn():
    from alfredo.work.context import work_conn
    return work_conn()
```

(If `tests/test_work_pipeline.py` doesn't already import the `work_db` fixture-based helper, this `pipeline_work_conn` local is self-contained.)

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py::test_pipeline_runs_followup_pass -v`
Expected: FAIL — `AttributeError: module 'alfredo.work.pipeline' has no attribute 'followup'` (pipeline doesn't import/run the follow-up pass yet).

- [ ] **Step 3: Add the follow-up pass to the pipeline**

In `alfredo/work/pipeline.py`, add the import:

```python
from alfredo.work import followup
```

In `run_work_pipeline`, after the existing `store.advance_watermarks(conn, cands)` line and before `return`, insert the guarded follow-up pass and extend the return dict:

```python
    # --- follow-up pass (awaiting-reply): Ramiro's own unanswered asks ---
    fopen, fclosed = 0, 0
    try:
        units = followup.collect_followups(conn, token=token, http=http, now=now,
                                           followup_days=config.WORK_FOLLOWUP_DAYS)
        fverdicts = followup.classify_followups(units, today=today, run=run,
                                                model=config.WORK_CLASSIFIER_MODEL)
        store.upsert_followups(conn, units, fverdicts)
        awaiting = {v.conv_key for v in fverdicts if v.awaiting}
        fopen = len(awaiting)
        fclosed = store.reconcile_followups(conn, awaiting)
    except Exception as e:   # follow-up pass nunca debe tirar abajo el render incoming
        print(f"follow-up pass falló: {e}", file=sys.stderr)

    return {"candidates": len(cands), "items": res["inserted"],
            "new_by_kind": res.get("new_by_kind"),
            "followups": fopen, "followups_closed": fclosed}
```

(Delete the old single-line `return {...}` it replaces.)

In `alfredo/cli.py`, update `_cmd_work_run` (`cli.py:149`) to print the follow-up counts:

```python
def _cmd_work_run(args) -> int:
    from alfredo.work.context import work_conn
    conn = work_conn()
    res = _run_work_pipeline(conn)
    print(f"candidatos={res['candidates']} items_nuevos={res['items']} "
          f"seguimientos={res['followups']} cerrados={res['followups_closed']}")
    return 0
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_pipeline.py -q`
Expected: PASS (new follow-up-pass test + the existing v2-1 wiring test stay green).

- [ ] **Step 5: Commit**

```bash
git add alfredo/work/pipeline.py alfredo/cli.py tests/test_work_pipeline.py
git commit -m "feat(work): run the follow-up pass in the work pipeline (guarded)"
```

---

### Task 7: Full-suite regression + live verification (deliverable)

**Files:** none changed — verifies the deliverable.

**Interfaces:** none.

- [ ] **Step 1: Run the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS — all v2-2 additions plus the pre-existing 148, confirming the personal flow and the incoming work pass are unaffected.

- [ ] **Step 2: Live verification (user-gated — real Slack + real `claude -p`)**

This step hits the network and spends tokens; run only with the user present and `SLACK_BOT_TOKEN` exported.

Run:

```bash
.venv/bin/python -m alfredo work run
```

Expected: completes without aborting; console reports `candidatos=… items_nuevos=… seguimientos=N cerrados=M`. The follow-up pass searches Ramiro's last-14-day sent messages, judges each conversation on Opus, and upserts `seguimiento` items.

- [ ] **Step 3: Show the follow-ups + verify the clickable link**

```bash
.venv/bin/python -m alfredo work items
sqlite3 ~/.alfredo/alfredo-work.db \
  "SELECT source_ref, title, urgency, ext_url FROM items WHERE kind='seguimiento' AND status='open';"
```

Expected: `seguimiento` items appear ("Follow up with <who> re: <topic>") and EACH carries a non-empty `ext_url` Slack permalink (the hard requirement). Spot-check one URL opens the exact message in Slack. The earlier live render's `dudoso` items #5/#10/#11/#12 are the kind of asks this pass should now surface deliberately.

- [ ] **Step 4: No commit** (verification only). Report counts, a couple of example follow-ups, and confirm `ext_url` is populated.

---

## Self-Review

**Spec coverage** (against `docs/superpowers/specs/2026-06-23-alfredo-work-track-v2-design.md` §3.2):
- `seguimiento` kind sourced from Ramiro's own unanswered asks → Tasks 3, 4, 5. ✓
- Collection via `search.messages from:<@user> after:<14d>` + per-conversation tail (`conversations.replies` + `conversations.history(oldest=)`) → Task 2 (`search_sent_messages`, `fetch_conversation_tail`), Task 3. ✓
- Per-conversation Opus classifier returning `{awaiting, who, topic, urgency, reason}`, parallelized like the incoming classifier → Task 1 (`run_chunks`), Task 4. ✓ (`since_ts` is folded into urgency via the prompt's "compare Today to the conversation's date" rule, the spec's "urgency from age" intent.)
- Separate store path (`upsert_followups`/`reconcile_followups`), bypassing `apply_verdicts`/`SELF_SENDER` → Task 5; guard untouched (Global Constraints). ✓
- Synthetic `slack:followups` channel (kind slack, tier core), created on first run → Task 5 `_ensure_followups_channel`. ✓
- One open `seguimiento` per conversation, `source_ref=<conversation id>` via `UNIQUE(channel_id, source_ref)` → Task 5. ✓
- Reconcile to done → Task 5 `reconcile_followups`, tested incl. reopen cycle. ✓
- Clickable `ext_url = chat.getPermalink` (hard requirement) → Task 2 `get_permalink`, Task 3 (permalink on unit), Task 5 (written to `ext_url`), Task 7 (verified). ✓
- Bounded 14-day window → Task 3 (`WORK_FOLLOWUP_DAYS`). ✓
- Wired into `work run`, guarded so it can't abort the incoming render → Task 6. ✓
- `items.kind` gains `seguimiento` with no DDL → Task 5 (plain TEXT value). ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases"; every code step shows full code; every command has an expected result.

**Type consistency:** `run_chunks(..., map_rows)` (Task 1) is consumed by `classify_followups` (Task 4) with `_rows_to_followups`. `FollowupUnit` fields (`channel_id, channel_name, conv_key, ask_ts, ask_text, transcript, permalink`) are defined in Task 3 and consumed identically in Tasks 4–6 and the Task 5 tests. `FollowupVerdict` fields (`conv_key, awaiting, who, topic, urgency, reason`) defined in Task 4, consumed in Tasks 5–6. `conv_key` is the Slack conversation id throughout; `source_ref=conv_key`; the item's `channel_id` is the followups-channel db id (distinct, set in Task 5). `collect_followups`/`classify_followups`/`upsert_followups`/`reconcile_followups` signatures match between the pipeline call site (Task 6) and their definitions (Tasks 3–5). The items INSERT column list (18 cols) matches the work DB schema (16 base + `ext_status`, `ext_url` from `WORK_ITEM_COLUMNS`).

**Known scope note (not a gap):** v2-2 keys follow-ups per *conversation* (`conv_key = channel_id`), anchored on Ramiro's latest ask there — so two asks in one DM collapse to one item (spec-accepted). In-thread channel replies are captured opportunistically via `conversations.replies(ts=ask_ts)`; a reply Ramiro made deep inside someone else's thread may resolve to the channel root — acceptable for v2-2, since the live data is overwhelmingly DMs/group-DMs.

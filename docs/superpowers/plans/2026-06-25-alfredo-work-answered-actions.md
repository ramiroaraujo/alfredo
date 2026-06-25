# Answered-Action Reconcile Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Auto-close open work `action`/`uncertain` items that Ramiro has since answered in the same Slack conversation — the mirror image of the `followup` follow-up reconcile.

**Architecture:** A new guarded pass in `run_work_pipeline`. For each open incoming ask (`action`/`uncertain`), it pulls the conversation tail after the ask (reusing `slack.fetch_conversation_tail`); only when Ramiro himself has replied does it ask the Opus classifier "did Ramiro's reply resolve this?" — resolved items are marked `done`. New `alfredo/work/answered.py` mirrors `alfredo/work/followup.py`; a new prompt `classifier_answered_prompt.md` mirrors the follow-up prompt.

**Tech Stack:** Python 3.14, stdlib + pytest. Slack Web API via the user xoxp token. `claude -p` classifier on `config.WORK_CLASSIFIER_MODEL` (Opus). Run tests with `.venv/bin/python -m pytest` (never bare `python`).

## Global Constraints

- **Forward mechanism, not a bulk reprocess.** This pass runs every work-run cycle. It re-checks open `action`/`uncertain` items; it never re-classifies the whole window or touches closed items.
- **Scope of items:** `status='open'` AND `kind IN ('action','uncertain')` AND `source_ref` containing a `:` (real Slack `channel:ts`). NEVER `followup` (that is the opposite direction, already reconciled by `reconcile_followups`).
- **Pre-filter before any model call:** only build a unit / call the classifier when Ramiro (`config.work_slack_user_id()`) authored at least one message in the conversation tail after the ask. Items with no self-reply stay open and cost no model call.
- **Resolution is the classifier's call.** ✅ resolved → `store.mark_item(done)`. Not resolved → item stays open untouched.
- **Token from env only** (`SLACK_BOT_TOKEN`); never written to repo/toml/DB/logs.
- **Tests 100% synthetic:** no real Slack ids/workspace/emails/tokens. Use `U_TEST`, `C9`, `D1`, etc.; HTTP is always the injectable fake; `run` (claude) is always stubbed.
- **English:** the prompt instructs English `reason` output (work surface), consistent with [[alfredo-work-english]].
- **Model:** classifier runs on `config.WORK_CLASSIFIER_MODEL` (Opus), passed via the `model` param.
- **Every commit ends with the two trailers** (verbatim):
  ```
  Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01Tgmtd844yMF57uEurkDdW5
  ```
- **Branch:** `alfredo-work-track` (already checked out). Do not stage the other session's unrelated working-tree files (whatsapp.py etc.).

---

## File Structure

- `alfredo/work/answered.py` — **create**: `AnsweredUnit`, `collect_answered_candidates`, `AnsweredVerdict`, `_rows_to_answered`, `classify_answered` (mirrors `followup.py`).
- `alfredo/classifier_answered_prompt.md` — **create**: the resolution-judgment prompt.
- `alfredo/store.py` — **modify**: add `reconcile_answered`.
- `alfredo/work/pipeline.py` — **modify**: guarded answered-action pass + `answered_closed` result key.
- `alfredo/cli.py` — **modify**: print `respondidos={...}` in `_cmd_work_run`.
- `tests/test_work_answered.py` — **create** (Task 1).
- `tests/test_work_pipeline.py`, `tests/test_work_cli.py` — **modify** (Task 2).

---

## Task 1: Answered-action module + prompt

**Files:**
- Create: `alfredo/work/answered.py`
- Create: `alfredo/classifier_answered_prompt.md`
- Test: `tests/test_work_answered.py`

**Interfaces:**
- Consumes: `slack.fetch_conversation_tail(channel, ask_ts, *, token, http)`, `slack._user_name`, `slack._ts_to_rfc3339`, `slack.SlackError`, `slack._http`; `classifier.run_chunks(cands, *, today, dismissed_hints, run, prompt_path, context, model, map_rows)`; `Candidate.from_text`, `SELF_SENDER`; `config.work_slack_user_id`, `config.SLACK_TOKEN_ENV`; `WORK_CONTEXT`.
- Produces:
  - `AnsweredUnit(item_id:int, ref:str, channel_id:str, ask_ts:str, ask_text:str, transcript:str)`
  - `collect_answered_candidates(conn, *, token=None, http=slack._http) -> list[AnsweredUnit]`
  - `AnsweredVerdict(item_id:int, resolved:bool, reason:str|None)`
  - `_rows_to_answered(rows:list[dict]) -> list[AnsweredVerdict]`
  - `classify_answered(units, *, today, run=run_cmd, model=None) -> list[AnsweredVerdict]`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_work_answered.py`:

```python
from alfredo import db
from alfredo.work import answered
from alfredo.work.context import work_conn
from tests.test_slack_source import fake_http


def _ch(conn):
    return db.upsert_channel(conn, kind="slack", ext_id="D1", name="DM Mehdi", tier="watch")


def _item(conn, ch, *, kind="action", status="open", title="Tell Mehdi where X lives",
          ref="D1:100.0", excerpt="where do i find X?"):
    cur = conn.execute(
        "INSERT INTO items (channel_id, kind, status, title, source_ref, source_excerpt) "
        "VALUES (?,?,?,?,?,?)", (ch, kind, status, title, ref, excerpt))
    conn.commit()
    return cur.lastrowid


# fetch_conversation_tail calls conversations.replies then conversations.history.
def _tail_http(replies_msgs, history_msgs, users=None):
    resp = {
        "conversations.replies": {"ok": True, "messages": replies_msgs},
        "conversations.history": {"ok": True, "messages": history_msgs},
    }
    if users is not None:
        resp["users.info"] = {"ok": True, "user": users}
    return fake_http(resp)


def test_collect_builds_unit_when_ramiro_replied(work_db):
    conn = work_conn()
    ch = _ch(conn)
    iid = _item(conn, ch)
    # history (newest-first) has Ramiro's reply after the ask; replies = just the parent (no thread)
    http = _tail_http(
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[{"ts": "101.0", "user": "U_TEST", "text": "It's in the DesiredTreatment table"}],
    )
    units = answered.collect_answered_candidates(conn, token="t", http=http)
    assert len(units) == 1
    u = units[0]
    assert u.item_id == iid and u.ref == str(iid) and u.channel_id == "D1" and u.ask_ts == "100.0"
    assert "DesiredTreatment" in u.transcript        # Ramiro's reply is captured
    assert "where do i find X?" in u.transcript       # the ask is the first line


def test_collect_skips_when_ramiro_never_replied(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch)
    http = _tail_http(
        replies_msgs=[{"ts": "100.0", "user": "U_OTHER", "text": "where do i find X?"}],
        history_msgs=[{"ts": "102.0", "user": "U_OTHER", "text": "any update?"}],  # only the asker
    )
    assert answered.collect_answered_candidates(conn, token="t", http=http) == []


def test_collect_ignores_seguimiento_and_closed_and_no_colon(work_db):
    conn = work_conn()
    ch = _ch(conn)
    _item(conn, ch, kind="followup", ref="D1:200.0")          # wrong direction
    _item(conn, ch, kind="action", status="done", ref="D1:201.0")  # closed
    _item(conn, ch, kind="action", ref="noColonKey")             # not a channel:ts ref
    http = _tail_http(replies_msgs=[], history_msgs=[{"ts": "9.0", "user": "U_TEST", "text": "hi"}])
    assert answered.collect_answered_candidates(conn, token="t", http=http) == []


def test_rows_to_answered_filters_bad_refs():
    rows = [{"ref": "42", "resolved": True, "reason": "answered"},
            {"resolved": True},                 # no ref → skipped
            {"ref": "notanint", "resolved": True}]  # non-int ref → skipped
    out = answered._rows_to_answered(rows)
    assert len(out) == 1 and out[0].item_id == 42 and out[0].resolved is True


def test_classify_answered_maps_resolved(work_db):
    units = [answered.AnsweredUnit(item_id=7, ref="7", channel_id="D1", ask_ts="100.0",
                                   ask_text="where do i find X?", transcript="Them: ...\nRamiro: ...")]
    captured = {}
    def fake_run(args, **kw):
        captured["args"] = args
        return '{"type":"result","is_error":false,"result":"[{\\"ref\\":\\"7\\",\\"resolved\\":true,\\"reason\\":\\"pointed to the table\\"}]"}'
    out = answered.classify_answered(units, today="2026-06-25", run=fake_run, model="claude-opus-4-8")
    assert len(out) == 1 and out[0].item_id == 7 and out[0].resolved is True
    assert "--model" in captured["args"] and "claude-opus-4-8" in captured["args"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_answered.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'alfredo.work.answered'`.

- [ ] **Step 3: Create the prompt**

Create `alfredo/classifier_answered_prompt.md`:

```
{{WORK_CONTEXT}}

Today is {{TODAY}}. Each item below is ONE Slack conversation. The first line ("Them:") is an
incoming ask directed at Ramiro; the lines after it are what was said next — including Ramiro's
own replies, marked "Ramiro (vos):". Ramiro HAS replied at least once. Decide whether Ramiro's
reply ALREADY RESOLVED the ask, so it no longer needs an action from him.

Return a JSON array. Per conversation output an object:
{"ref": "<the [ref] in brackets>", "resolved": true|false, "reason": "<one short line in English, or null>"}

Rubric:
- resolved=true: Ramiro answered the question or handled the request — a direct answer, pointing
  them to the resource/table/PR, confirming he did or will do it, or the asker acknowledging
  ("thanks", "got it", "nice"). The loop is closed from Ramiro's side.
- resolved=false: Ramiro only asked a clarifying question back, changed the subject, or his reply
  did not actually address the ask — it still needs him.

Write `reason` in English. Messages:
{{MESSAGES}}

Return ONLY the JSON array.
```

- [ ] **Step 4: Create the module**

Create `alfredo/work/answered.py`:

```python
"""Answered-action reconcile: an incoming ask to Ramiro that he HAS since answered → done.
Mirror image of follow-up detection (followup.py): there he is the asker; here he is the answerer."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from alfredo import classifier, config
from alfredo.shell import run_cmd
from alfredo.sources import slack
from alfredo.sources.base import SELF_SENDER, Candidate
from alfredo.work.context import WORK_CONTEXT

ANSWERED_PROMPT = Path(__file__).parent.parent / "classifier_answered_prompt.md"


@dataclass
class AnsweredUnit:
    item_id: int
    ref: str          # str(item_id) — the classifier ref key
    channel_id: str   # real Slack conversation id (from source_ref)
    ask_ts: str       # epoch ts of the incoming ask
    ask_text: str
    transcript: str   # "Them: <ask>\nRamiro (vos): <reply>\n..."


def collect_answered_candidates(conn, *, token: str | None = None,
                                http=slack._http) -> list[AnsweredUnit]:
    token = token or os.environ[config.SLACK_TOKEN_ENV]
    user_id = config.work_slack_user_id()
    rows = conn.execute(
        "SELECT id, title, source_ref, source_excerpt FROM items "
        "WHERE status='open' AND kind IN ('action','uncertain') AND source_ref LIKE '%:%'"
    ).fetchall()
    names: dict = {}
    units: list[AnsweredUnit] = []
    for r in rows:
        channel, _, ask_ts = r["source_ref"].rpartition(":")
        if not channel or not ask_ts:
            continue
        try:
            tail = slack.fetch_conversation_tail(channel, ask_ts, token=token, http=http)
        except slack.SlackError:
            continue
        if not any(m.get("user") == user_id for m in tail):   # Ramiro never replied → still his
            continue
        ask_text = r["source_excerpt"] or r["title"]
        lines = [f"Them: {ask_text}"]
        for m in tail:
            who = (SELF_SENDER if m.get("user") == user_id
                   else slack._user_name(m.get("user"), token=token, http=http, cache=names))
            txt = (m.get("text") or "").strip()
            if txt:
                lines.append(f"{who}: {txt}")
        units.append(AnsweredUnit(
            item_id=r["id"], ref=str(r["id"]), channel_id=channel,
            ask_ts=ask_ts, ask_text=ask_text, transcript="\n".join(lines)))
    return units


@dataclass
class AnsweredVerdict:
    item_id: int
    resolved: bool
    reason: str | None


def _rows_to_answered(rows: list[dict]) -> list["AnsweredVerdict"]:
    out: list[AnsweredVerdict] = []
    for r in rows:
        ref = r.get("ref")
        if not ref:
            continue
        try:
            item_id = int(ref)
        except (TypeError, ValueError):
            continue
        out.append(AnsweredVerdict(item_id=item_id, resolved=bool(r.get("resolved")),
                                   reason=r.get("reason")))
    return out


def classify_answered(units: list[AnsweredUnit], *, today: str, run=run_cmd,
                      model: str | None = None) -> list[AnsweredVerdict]:
    cands = [Candidate.from_text(
        channel_kind="slack", channel_ext_id=u.channel_id, channel_name=u.channel_id,
        source_ref=u.ref, sender=SELF_SENDER, ts=slack._ts_to_rfc3339(u.ask_ts),
        text=u.transcript) for u in units]
    return classifier.run_chunks(cands, today=today, dismissed_hints=(), run=run,
                                 prompt_path=ANSWERED_PROMPT,
                                 context={"WORK_CONTEXT": WORK_CONTEXT}, model=model,
                                 map_rows=_rows_to_answered)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_answered.py -v`
Expected: PASS (5 tests).

- [ ] **Step 6: Commit**

```bash
git add alfredo/work/answered.py alfredo/classifier_answered_prompt.md tests/test_work_answered.py
git commit   # subject: feat(work): answered-action module (mirror of follow-ups) + trailers
```

---

## Task 2: Store reconcile + pipeline + CLI wiring

**Files:**
- Modify: `alfredo/store.py` (append `reconcile_answered`)
- Modify: `alfredo/work/pipeline.py` (guarded answered pass + result key)
- Modify: `alfredo/cli.py:154-162` (`_cmd_work_run` print)
- Test: `tests/test_work_pipeline.py` (append), `tests/test_work_cli.py` (append)

**Interfaces:**
- Consumes: Task 1 `answered.collect_answered_candidates`, `answered.classify_answered`; `store.mark_item` (pre-existing).
- Produces: `store.reconcile_answered(conn, resolved_item_ids) -> int`; `run_work_pipeline` result gains `"answered_closed": int`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_work_answered.py` (store helper lives with the feature):

```python
from alfredo import store


def test_reconcile_answered_closes_open_only(work_db):
    conn = work_conn()
    ch = _ch(conn)
    a = _item(conn, ch, kind="action", ref="D1:300.0")
    b = _item(conn, ch, kind="action", status="done", ref="D1:301.0")
    closed = store.reconcile_answered(conn, [a, b, 9999])  # b already done, 9999 missing
    assert closed == 1
    assert conn.execute("SELECT status FROM items WHERE id=?", (a,)).fetchone()[0] == "done"
```

Append to `tests/test_work_pipeline.py`:

```python
def test_pipeline_runs_answered_pass(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.work_notifier, "notify_work",
                        lambda *a, **k: {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0})
    monkeypatch.setattr(wp.answered, "collect_answered_candidates", lambda *a, **k: ["U"])
    monkeypatch.setattr(wp.answered, "classify_answered",
                        lambda *a, **k: [wp.answered.AnsweredVerdict(item_id=5, resolved=True, reason="x")])
    monkeypatch.setattr(wp.store, "reconcile_answered", lambda conn, ids: len(ids))

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["answered_closed"] == 1   # one resolved id reconciled


def test_pipeline_swallows_answered_error(work_db, monkeypatch):
    from alfredo.work import pipeline as wp
    from alfredo.work.context import work_conn

    monkeypatch.setattr(wp.work_collector, "collect_work", lambda *a, **k: [])
    monkeypatch.setattr(wp.classifier, "classify", lambda *a, **k: [])
    monkeypatch.setattr(wp.deduper, "resolve",
                        lambda *a, **k: wp.deduper.ResolveResult(new_items=[], updates=[]))
    monkeypatch.setattr(wp.followup, "collect_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.followup, "classify_followups", lambda *a, **k: [])
    monkeypatch.setattr(wp.work_notifier, "notify_work",
                        lambda *a, **k: {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0})
    def boom(*a, **k):
        raise RuntimeError("slack down")
    monkeypatch.setattr(wp.answered, "collect_answered_candidates", boom)

    conn = work_conn()
    res = wp.run_work_pipeline(conn, token="t", http=None, run=lambda *a, **k: "[]", now=None)
    assert res["answered_closed"] == 0   # error swallowed, defaults to 0
```

Append to `tests/test_work_cli.py`:

```python
def test_work_run_prints_answered(work_db, monkeypatch, capsys):
    from alfredo import cli
    monkeypatch.setattr(cli, "_run_work_pipeline", lambda conn, **kw: {
        "candidates": 0, "items": 0, "new_by_kind": {}, "followups": 0, "followups_closed": 0,
        "answered_closed": 3, "notify": {"posted": 0, "done": 0, "dismissed": 0, "annotated": 0}})
    assert cli.main(["work", "run"]) == 0
    assert "respondidos=3" in capsys.readouterr().out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_work_answered.py::test_reconcile_answered_closes_open_only tests/test_work_pipeline.py -k answered tests/test_work_cli.py -k answered -v`
Expected: FAIL — `AttributeError: module 'alfredo.store' has no attribute 'reconcile_answered'` and `module 'alfredo.work.pipeline' has no attribute 'answered'`, CLI missing `respondidos=`.

- [ ] **Step 3: Add the store helper**

Append to `alfredo/store.py`:

```python
def reconcile_answered(conn, resolved_item_ids) -> int:
    """Closes (done) the open items that the classifier judged already answered by Ramiro.
    Defensive: only touches the ones still 'open'. Mirrors reconcile_followups."""
    closed = 0
    for iid in resolved_item_ids:
        row = conn.execute("SELECT status FROM items WHERE id=?", (iid,)).fetchone()
        if row and row["status"] == "open":
            mark_item(conn, iid, "done")
            closed += 1
    return closed
```

- [ ] **Step 4: Wire the pipeline**

In `alfredo/work/pipeline.py`, add the import next to the other work imports:

```python
from alfredo.work import answered
```

After the follow-up pass and BEFORE the notifier pass, insert the guarded answered pass:

```python
    # --- answered-action reconcile: incoming asks Ramiro has since answered → done ---
    answered_closed = 0
    try:
        aunits = answered.collect_answered_candidates(conn, token=token, http=http)
        averdicts = answered.classify_answered(aunits, today=today, run=run,
                                               model=config.WORK_CLASSIFIER_MODEL)
        resolved = [v.item_id for v in averdicts if v.resolved]
        answered_closed = store.reconcile_answered(conn, resolved)
    except Exception as e:   # a network/classifier failure must not bring down the run
        print(f"answered-action pass failed: {e}", file=sys.stderr)
```

Add `"answered_closed": answered_closed` to the returned dict (alongside `"followups"`, `"notify"`, etc.).

- [ ] **Step 5: Wire the CLI**

In `alfredo/cli.py`, extend the `_cmd_work_run` print to include the answered count:

```python
    print(f"candidatos={res['candidates']} items_nuevos={res['items']} "
          f"seguimientos={res['followups']} cerrados={res['followups_closed']} "
          f"respondidos={res.get('answered_closed', 0)} "
          f"posteados={n.get('posted', 0)} hechos={n.get('done', 0)} "
          f"descartados={n.get('dismissed', 0)}")
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_work_answered.py tests/test_work_pipeline.py tests/test_work_cli.py -v`
Expected: PASS (Task 1 tests + the 4 new ones).

- [ ] **Step 7: Run the full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS — all green.

- [ ] **Step 8: Commit**

```bash
git add alfredo/store.py alfredo/work/pipeline.py alfredo/cli.py tests/test_work_answered.py tests/test_work_pipeline.py tests/test_work_cli.py
git commit   # subject: feat(work): wire answered-action reconcile into work-run + trailers
```

---

## Notes for the implementer

- `fetch_conversation_tail` calls `conversations.replies` THEN `conversations.history`; `fake_http` returns one response per method, so a tail-based test seeds both. It returns messages oldest-first, excludes the ask ts itself and subtypes, and dedups by ts.
- The pre-filter (`any(m["user"] == user_id ...)`) is what bounds cost: most open actions have no self-reply and never reach the model.
- Placement is deliberate: the answered pass runs AFTER the follow-up pass and BEFORE the notifier pass, so a just-resolved item is `done` before `post_new` (skips it) and `annotate_closed` strikes its message if it was already posted.
- Do NOT include `followup` — that direction is owned by `reconcile_followups`. Do NOT re-classify or touch closed items.

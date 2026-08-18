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
    transcript: str   # "Them: <ask>\nRamiro (you): <reply>\n..."


def collect_answered_candidates(conn, *, token: str | None = None, http=slack._http,
                                no_reply_ok_ids=frozenset()) -> list[AnsweredUnit]:
    """Items in `no_reply_ok_ids` (stale re-list candidates) are checked even when Ramiro
    never replied — the thread may show the ask got concluded without him."""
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
        if not tail:   # silent thread → nothing to judge
            continue
        if r["id"] not in no_reply_ok_ids and \
                not any(m.get("user") == user_id for m in tail):   # Ramiro never replied → still his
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

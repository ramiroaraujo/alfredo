"""Follow-up (awaiting-reply) detection: Ramiro's own unanswered Slack asks."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alfredo import classifier, config
from alfredo.shell import run_cmd
from alfredo.sources import slack
from alfredo.sources.base import SELF_SENDER, Candidate
from alfredo.work.context import WORK_CONTEXT

FOLLOWUP_PROMPT = Path(__file__).parent.parent / "classifier_followup_prompt.md"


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
        ref = r.get("ref")
        if not ref:
            continue
        urgency = (r.get("urgency") or "none").lower()
        if urgency not in ("none", "low", "medium", "high"):
            urgency = "none"
        out.append(FollowupVerdict(
            conv_key=ref, awaiting=bool(r.get("awaiting")),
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

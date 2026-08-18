"""Work notifier: posts open items to the Slack self-DM and reconciles via reactions.
✅ (white_check_mark) → done; ❌ (x) → dismissed. Serverless: reads reactions.get on each run."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from alfredo import config, store
from alfredo.sources import slack

WHITE_CHECK = "white_check_mark"   # ✅ → done
X_MARK = "x"                       # ❌ → dismissed

_EMOJI = {"action": "📋", "uncertain": "🔎", "followup": "↩️"}
# Internal kind enum is Spanish; the work surface displays an English label.
_KIND_LABEL = {"action": "action", "uncertain": "review", "followup": "follow-up", "notice": "heads-up"}
_CLOSE_MARK = {"done": "✅", "dismissed": "✖️", "merged": "✖️"}
_BA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _local_hhmm(source_ts) -> str | None:
    """RFC3339 with tz → 'dd/mm HH:MM' in Buenos Aires time. None if naive/absent."""
    if not source_ts:
        return None
    try:
        dt = datetime.fromisoformat(source_ts)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(_BA_TZ).strftime("%d/%m %H:%M")


def _business_days_since(then, today) -> int:
    """Weekdays elapsed from date `then` to date `today`; Sat/Sun don't count."""
    n, d = 0, then
    while d < today:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def stale_item_ids(conn, *, now=None) -> set[int]:
    """Open items whose DM post is >= WORK_STALE_BUSINESS_DAYS weekdays old (BA local dates)."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(_BA_TZ).date()
    out = set()
    for row in store.items_open_posted(conn):
        posted = datetime.fromtimestamp(float(row["dm_ts"]), tz=timezone.utc).astimezone(_BA_TZ).date()
        if _business_days_since(posted, today) >= config.WORK_STALE_BUSINESS_DAYS:
            out.add(row["id"])
    return out


def _build_text(row, *, permalink, stale: bool = False) -> str:
    emoji = _EMOJI.get(row["kind"], "📌")
    label = _KIND_LABEL.get(row["kind"], row["kind"])
    lines = [f"{emoji} [{label}] {row['title']}"]
    if stale:
        lines.append("⏰ re-listed — still open")
    if row["detail"]:
        lines.append(row["detail"])
    hhmm = _local_hhmm(row["source_ts"])
    lines.append(f"via {row['channel']} · {hhmm}" if hhmm else f"via {row['channel']}")
    if permalink:
        lines.append(f"🔗 {permalink}")
    return "\n".join(lines)


def _ensure_permalink(conn, row, *, token, http) -> str | None:
    """ext_url if it exists (followup); otherwise builds it from source_ref ('chan:ts') and caches it."""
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
            print(f"notifier: reactions.get failed item #{row['id']}: {e}", file=sys.stderr)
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
            print(f"notifier: chat.update failed item #{row['id']}: {e}", file=sys.stderr)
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
            print(f"notifier: chat.postMessage failed item #{row['id']}: {e}", file=sys.stderr)
            continue
        store.mark_dm_posted(conn, row["id"], channel=dm, ts=ts)
        n += 1
    return n


def repost_stale(conn, dm, stale_ids, *, token, http) -> int:
    """Re-list stale still-open items: fresh DM message with a stale marker; the old
    message gets struck through so the ✅/❌ reaction lands on the live one."""
    n = 0
    for row in store.items_open_posted(conn):   # fresh query: skips items closed this run
        if row["id"] not in stale_ids:
            continue
        permalink = _ensure_permalink(conn, row, token=token, http=http)
        try:
            ts = slack.post_message(dm, _build_text(row, permalink=permalink, stale=True),
                                    token=token, http=http)
        except slack.SlackError as e:
            print(f"notifier: re-list failed item #{row['id']}: {e}", file=sys.stderr)
            continue
        try:
            slack.update_message(row["dm_channel"], row["dm_ts"],
                                 f"🔁 ~{row['title']}~ (re-listed below)", token=token, http=http)
        except slack.SlackError as e:   # old message stays live-looking, but reactions follow dm_ts
            print(f"notifier: strike of re-listed item #{row['id']} failed: {e}", file=sys.stderr)
        store.mark_dm_posted(conn, row["id"], channel=dm, ts=ts)
        n += 1
    return n


def notify_work(conn, *, token=None, http=slack._http, stale_ids=frozenset()) -> dict:
    token = token or os.environ[config.SLACK_TOKEN_ENV]
    self_id = config.work_slack_user_id()
    done, dismissed = reconcile_reactions(conn, token=token, http=http, self_id=self_id)
    annotated = annotate_closed(conn, token=token, http=http)
    posted = reposted = 0
    try:
        dm = slack.resolve_self_dm(user_id=self_id, token=token, http=http)
        if stale_ids:
            reposted = repost_stale(conn, dm, stale_ids, token=token, http=http)
        posted = post_new(conn, dm, token=token, http=http, self_id=self_id)
    except slack.SlackError as e:   # couldn't resolve/post → reconcile/annotate already stood firm
        print(f"notifier: posting skipped ({e})", file=sys.stderr)
    return {"posted": posted, "reposted": reposted, "done": done, "dismissed": dismissed,
            "annotated": annotated}

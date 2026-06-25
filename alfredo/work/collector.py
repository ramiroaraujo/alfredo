# alfredo/work/collector.py
"""Work-track collection orchestration. Plan 1: Slack only."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

from alfredo import config, db
from alfredo.sources import slack
from alfredo.sources.base import Candidate
from alfredo.sources.slack import MENTIONS_EXT_ID


def collect_work(conn, *, token: str | None = None, http=slack._http,
                 now: datetime | None = None, seed_days: int = config.SEED_DAYS,
                 broad: bool = False) -> list[Candidate]:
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
        if ch["ext_id"] == slack.FOLLOWUPS_EXT_ID:
            continue   # canal sintético de seguimientos (v2-2): no es un canal Slack real
        try:
            wm = db.get_watermark(conn, ch["ext_id"])
            use_wm = (not broad) and wm and wm["last_ts"]   # broad re-reads from the seed floor
            if ch["ext_id"] == MENTIONS_EXT_ID:
                if use_wm:
                    # search.messages after: is day-exclusive; overlap one day back so a
                    # mention arriving later on the watermark's own calendar day isn't skipped.
                    # The UNIQUE(channel_id, source_ref) constraint dedups the re-fetched older ones.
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
        except slack.SlackError as e:
            # Un canal inaccesible (archivado, expulsado, usuario desactivado, DM de
            # Slackbot → channel_not_found) no debe abortar todo el barrido.
            print(f"work collector: canal {ch['name']} ({ch['ext_id']}) salteado: {e}",
                  file=sys.stderr)
            continue
    return out

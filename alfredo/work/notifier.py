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
# Internal kind enum is Spanish; the work surface displays an English label.
_KIND_LABEL = {"accion": "action", "dudoso": "review", "seguimiento": "follow-up", "aviso": "heads-up"}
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
    label = _KIND_LABEL.get(row["kind"], row["kind"])
    lines = [f"{emoji} [{label}] {row['title']}"]
    if row["detail"]:
        lines.append(row["detail"])
    hhmm = _local_hhmm(row["source_ts"])
    lines.append(f"via {row['channel']} · {hhmm}" if hhmm else f"via {row['channel']}")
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

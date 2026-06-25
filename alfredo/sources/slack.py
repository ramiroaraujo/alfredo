# alfredo/sources/slack.py
"""Slack source (user-token Web API). No CLI exists; we hit slack.com/api over HTTPS.
HTTP is injectable (HttpCaller) so tests never touch the network."""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone

from alfredo.sources.base import Candidate, SELF_SENDER

_API = "https://slack.com/api/"
HttpCaller = Callable[[str, dict, str], dict]

MENTIONS_EXT_ID = "slack:mentions"
FOLLOWUPS_EXT_ID = "slack:followups"

_SEARCH_MAX_PAGES = 5  # 5 × 100 = 500 matches; search.messages has no cursor, only pages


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


def search_sent_messages(*, user_id: str, token, http=_http,
                         after_date: str | None) -> list[dict]:
    """Mensajes propios recientes de Ramiro (para detectar asks sin responder)."""
    query = f"from:<@{user_id}>"
    if after_date:
        query += f" after:{after_date}"
    return _search_all_pages(query, token=token, http=http)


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

"""Personal Gmail collector via gws-personal."""
from __future__ import annotations

import json
from email.utils import parsedate_to_datetime

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner


def _domain(email: str) -> str:
    return email.split("@", 1)[-1].lower() if "@" in email else email.lower()


def _to_date(raw: str) -> str:
    """Normalizes Gmail's RFC2822 date ('Fri, 19 Jun 2026 ...') to 'YYYY-MM-DD'.
    The email watermark has day granularity (Gmail `after:` is per day),
    so we store ts as a date — consistent with what the collector expects."""
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return ""


def collect_gmail(
    *,
    after_date: str | None,
    run: Runner = run_cmd,
    max_results: int = 50,
) -> list[Candidate]:
    q = "in:inbox"
    if after_date:
        q += f" after:{after_date}"
    params = json.dumps({"userId": "me", "q": q, "maxResults": max_results})
    list_args = [config.GWS_BIN, "gmail", "users", "messages", "list", "--params", params]
    listing = json.loads(run(list_args))

    out: list[Candidate] = []
    for ref in (listing.get("messages") or []):  # gws may return messages null
        read_args = [
            config.GWS_BIN, "gmail", "+read",
            "--id", ref["id"], "--headers", "--format", "json",
        ]
        msg = json.loads(run(read_args))
        sender = (msg.get("from") or {}).get("email") or "?"
        subject = msg.get("subject") or "(sin asunto)"
        body = msg.get("body_text") or ""
        out.append(Candidate.from_text(
            channel_kind="email",
            channel_ext_id=_domain(sender),
            channel_name=subject[:60],
            source_ref=msg.get("message_id") or ref["id"],
            sender=sender,
            ts=_to_date(msg.get("date") or ""),
            text=f"{subject}\n\n{body}".strip(),
        ))
    return out

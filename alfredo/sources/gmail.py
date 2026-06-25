"""Collector de Gmail personal vía gws-personal."""
from __future__ import annotations

import json
from email.utils import parsedate_to_datetime

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Candidate, Runner


def _domain(email: str) -> str:
    return email.split("@", 1)[-1].lower() if "@" in email else email.lower()


def _to_date(raw: str) -> str:
    """Normaliza la fecha RFC2822 de Gmail ('Fri, 19 Jun 2026 ...') a 'YYYY-MM-DD'.
    El watermark de email es de granularidad de día (Gmail `after:` es por día),
    así que guardamos ts como fecha — coherente con lo que espera el collector."""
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
    for ref in (listing.get("messages") or []):  # gws puede devolver messages null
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

"""Notifier: 1 nota a la nota personal de WhatsApp por corrida."""
from __future__ import annotations

from datetime import date, timedelta

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

DUE_SOON_DAYS = 2

_KIND_LABEL = {"action": "acción", "notice": "notice", "uncertain": "uncertain"}


def build_digest(conn, *, today: str, new_by_kind=None) -> str | None:
    today_d = date.fromisoformat(today)
    soon = (today_d + timedelta(days=DUE_SOON_DAYS)).isoformat()

    review = conn.execute(
        "SELECT count(*) FROM items WHERE status='pending_review'"
    ).fetchone()[0]

    due_rows = conn.execute(
        """SELECT title, due_date FROM items
           WHERE status='open' AND kind='notice' AND due_date IS NOT NULL
             AND due_date >= ? AND due_date <= ?
           ORDER BY due_date ASC""",
        (today, soon),
    ).fetchall()

    nb = new_by_kind or {}
    new_total = sum(nb.values())

    if not new_total and not review and not due_rows:
        return None

    parts = []
    if new_total:
        desglose = ", ".join(
            f"{nb[k]} {_KIND_LABEL.get(k, k)}"
            for k in ("action", "notice", "uncertain") if nb.get(k)
        )
        parts.append(f"🆕 {new_total} nuevos: {desglose}")
    if review:
        parts.append(f"{review} para revisar")
    if due_rows:
        ejemplo = due_rows[0]["title"]
        parts.append(f"{len(due_rows)} vence pronto ({ejemplo})")
    return "📋 " + " · ".join(parts)


def notify(conn, *, today: str, new_by_kind=None, run: Runner = run_cmd) -> bool:
    digest = build_digest(conn, today=today, new_by_kind=new_by_kind)
    if digest is None:
        return False
    run([config.WACLI_BIN, "send", "text", "--to", config.own_jid(), "--message", digest])
    return True

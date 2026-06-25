"""Wrapper for reminders-cli (keith/reminders-cli) behind the injectable run."""
from __future__ import annotations

import json

from alfredo import config
from alfredo.shell import run_cmd
from alfredo.sources.base import Runner

LIST_NAME = "Alfredo"
_PRIORITIES = ("none", "low", "medium", "high")


def ensure_list(*, run: Runner = run_cmd) -> None:
    out = run([config.REMINDERS_BIN, "show-lists"])
    names = {line.strip() for line in out.splitlines()}
    if LIST_NAME not in names:
        run([config.REMINDERS_BIN, "new-list", LIST_NAME])


def add_reminder(*, title: str, notes: str, due_date, due_time,
                 priority: str, run: Runner = run_cmd) -> None:
    prio = priority if priority in _PRIORITIES else "none"
    args = [config.REMINDERS_BIN, "add", LIST_NAME, title,
            "--notes", notes, "--priority", prio]
    if due_date:
        due = f"{due_date} {due_time}" if due_time else due_date
        args += ["--due-date", due]
    run(args)


def list_reminders(*, run: Runner = run_cmd) -> list[dict]:
    raw = run([config.REMINDERS_BIN, "show", LIST_NAME,
               "--format", "json", "--include-completed"])
    if not raw.strip():
        return []
    return [
        {
            "external_id": r.get("externalId"),
            "is_completed": bool(r.get("isCompleted")),
            "notes": r.get("notes") or "",
            "title": r.get("title") or "",
        }
        for r in json.loads(raw)
    ]


def complete_reminder(external_id: str, *, run: Runner = run_cmd) -> None:
    run([config.REMINDERS_BIN, "complete", LIST_NAME, external_id])


def delete_reminder(external_id: str, *, run: Runner = run_cmd) -> None:
    run([config.REMINDERS_BIN, "delete", LIST_NAME, external_id])

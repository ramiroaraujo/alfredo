"""Work-track seam: paths, classifier context, and the work DB connection."""
from __future__ import annotations

from pathlib import Path

from alfredo import config, db

WORK_PROMPT = Path(__file__).parent.parent / "classifier_work_prompt.md"

def _build_work_context() -> str:
    """Compose the classifier persona from the local (gitignored) work config.

    Identity (name/email/Slack handle) is private and lives in
    ``alfredo-work.local.toml``, never in the repo. Falls back to a neutral,
    PII-free persona when those keys are absent (e.g. CI)."""
    name = config.work_name() or "the user"
    extras = ", ".join(
        x for x in (config.work_email(),
                    f"Slack {config.work_slack_handle()}" if config.work_slack_handle() else "")
        if x
    )
    who = f"{name} ({extras})" if extras else name
    return (
        f"You are the assistant of {who}, a developer at Willow. "
        f"Surface ONLY what needs a personal action or reply from {name}. "
        "ALWAYS write every human-readable output field in English, even when the source message "
        "is in Spanish or another language — this is a work surface and must never emit Spanish."
    )


WORK_CONTEXT = _build_work_context()


def work_conn():
    conn = db.connect(config.WORK_DB_PATH)
    db.init_db(conn, extra_item_columns=config.WORK_ITEM_COLUMNS)
    return conn

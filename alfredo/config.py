"""Alfredo constants and paths. Private family data does NOT live here:
it's in ~/.alfredo/alfredo.local.toml (outside the repo), loaded via load_local()."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

ALFREDO_HOME = Path(os.environ.get("ALFREDO_HOME", Path.home() / ".alfredo"))
DB_PATH = ALFREDO_HOME / "alfredo.db"

# External binaries (env-overridable, useful in tests/CI).
WACLI_BIN = os.environ.get("ALFREDO_WACLI_BIN", "wacli")
GWS_BIN = os.environ.get("ALFREDO_GWS_BIN", "gws-personal")
CLAUDE_BIN = os.environ.get("ALFREDO_CLAUDE_BIN", "claude")
REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")

# Classifier.
CLASSIFIER_MODEL = "claude-sonnet-4-6"
# Vision (reading attachments: PDFs/images) — needs a multimodal model.
VISION_MODEL = "claude-sonnet-4-6"

# Speech-to-text (WhatsApp voice notes) — local mlx-whisper, no API key.
WHISPER_MODEL = os.environ.get("ALFREDO_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
TRANSCRIBE_LANG = os.environ.get("ALFREDO_TRANSCRIBE_LANG", "es")

# Initial seed: sweep the last month.
SEED_DAYS = 30


def _local_config_path() -> Path:
    override = os.environ.get("ALFREDO_LOCAL_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo.local.toml"


def load_local() -> dict:
    """Load the local config (PII). Returns {} if it doesn't exist."""
    path = _local_config_path()
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text())


def own_jid() -> str:
    """Own JID for the personal note ('message yourself')."""
    return load_local().get("own_jid", "")


def family_map() -> str:
    """Family map injected into the classifier (who each thing applies to)."""
    return load_local().get("family_map", "")


def seed_channel_defs() -> list[dict]:
    """Seed channel definitions (kind/ext_id/name/tier) from the local config."""
    return load_local().get("channels", [])


def gmail_account_index() -> str:
    """Gmail account index for the reminder URLs (.../mail/u/<n>/)."""
    return str(load_local().get("gmail_account_index", "0"))


def private_contacts() -> list[str]:
    """Whitelist of contact names whose private DMs are collected."""
    return load_local().get("private_contacts", [])


def people_map() -> str:
    """Relationship map (school people, etc.) injected into the classifier."""
    return load_local().get("people_map", "")


# --- Work track (Slack / Willow Gmail / ClickUp) ---
WORK_DB_PATH = ALFREDO_HOME / "alfredo-work.db"
WORK_ITEM_COLUMNS = (("ext_status", "TEXT"), ("ext_url", "TEXT"),
                     ("dm_channel", "TEXT"), ("dm_ts", "TEXT"), ("dm_closed_at", "TEXT"))
SLACK_TOKEN_ENV = "SLACK_BOT_TOKEN"

# Work classifier runs on a stronger model than the personal flow (Sonnet);
# env-overridable for a speed dial-down.
# See docs/superpowers/specs/2026-06-23-alfredo-work-track-v2-design.md.
WORK_CLASSIFIER_MODEL = os.environ.get("ALFREDO_WORK_MODEL", "claude-opus-4-8")

# Bounded windows keep the strong model practical (vs personal SEED_DAYS=30).
WORK_SEED_DAYS = 7        # first seed + daily broad re-eval lookback
WORK_FOLLOWUP_DAYS = 14   # awaiting-reply follow-up rescan window (used in v2-2)
WORK_STALE_BUSINESS_DAYS = 2   # re-list a posted, unacknowledged item after N weekdays (Sat/Sun don't count)


def _work_config_path() -> Path:
    override = os.environ.get("ALFREDO_WORK_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo-work.local.toml"


def load_work() -> dict:
    path = _work_config_path()
    return tomllib.loads(path.read_text()) if path.exists() else {}


def work_slack_user_id() -> str:
    return load_work().get("slack_user_id", "")


def work_slack_workspace() -> str:
    return load_work().get("slack_workspace", "")


def work_email() -> str:
    return load_work().get("work_email", "")


def work_name() -> str:
    """Display name for the work-track persona (classifier context)."""
    return load_work().get("work_name", "")


def work_slack_handle() -> str:
    """Slack @handle for the work-track persona (classifier context)."""
    return load_work().get("slack_handle", "")


# --- Control channel (WhatsApp self-chat → interactive Claude session) ---
# See docs/superpowers/specs/2026-07-14-whatsapp-control-channel-design.md.
CONTROL_MODEL = os.environ.get("ALFREDO_CONTROL_MODEL", "claude-opus-4-8")
CONTROL_PREFIX = "."
CONTROL_POLL_INTERVAL = 12       # seconds between polls
CONTROL_CONFIRM_TIMEOUT = 300    # seconds to await a destructive-op confirmation
CONTROL_REPLY_CAP = 3500         # max chars sent back to WhatsApp per reply
CONTROL_DEFAULT_ALLOWED_TOOLS = [
    "Read", "Grep", "Glob",
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)",
    "Bash(python -m alfredo items:*)", "Bash(python -m alfredo channels:*)",
]
# Repo root, used as the control session's working directory by default.
_REPO_ROOT = Path(__file__).resolve().parent.parent


def load_control() -> dict:
    return load_local().get("control", {})


def control_enabled() -> bool:
    return bool(load_control().get("enabled", False))


def control_prefix() -> str:
    return load_control().get("prefix", CONTROL_PREFIX)


def control_model() -> str:
    return load_control().get("model", CONTROL_MODEL)


def control_allowed_tools() -> list[str]:
    return load_control().get("allowed_tools", CONTROL_DEFAULT_ALLOWED_TOOLS)


def control_poll_interval() -> int:
    return int(load_control().get("poll_interval_secs", CONTROL_POLL_INTERVAL))


def control_confirm_timeout() -> int:
    return int(load_control().get("confirm_timeout_secs", CONTROL_CONFIRM_TIMEOUT))


def control_reply_cap() -> int:
    return int(load_control().get("reply_char_cap", CONTROL_REPLY_CAP))


def control_ack() -> bool:
    return bool(load_control().get("ack", True))


def control_working_dir() -> str:
    return load_control().get("working_dir", str(_REPO_ROOT))

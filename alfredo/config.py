"""Constantes y paths de Alfredo. Los datos familiares privados NO viven acá:
están en ~/.alfredo/alfredo.local.toml (fuera del repo), cargado con load_local()."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

ALFREDO_HOME = Path(os.environ.get("ALFREDO_HOME", Path.home() / ".alfredo"))
DB_PATH = ALFREDO_HOME / "alfredo.db"

# Binarios externos (overridables por env, útil en tests/CI).
WACLI_BIN = os.environ.get("ALFREDO_WACLI_BIN", "wacli")
GWS_BIN = os.environ.get("ALFREDO_GWS_BIN", "gws-personal")
CLAUDE_BIN = os.environ.get("ALFREDO_CLAUDE_BIN", "claude")
REMINDERS_BIN = os.environ.get("ALFREDO_REMINDERS_BIN", "reminders")

# Classifier.
CLASSIFIER_MODEL = "claude-sonnet-4-6"
# Visión (leer adjuntos: PDFs/imágenes) — necesita modelo multimodal.
VISION_MODEL = "claude-sonnet-4-6"

# Seed inicial: barrer el último mes.
SEED_DAYS = 30


def _local_config_path() -> Path:
    override = os.environ.get("ALFREDO_LOCAL_CONFIG")
    return Path(override) if override else ALFREDO_HOME / "alfredo.local.toml"


def load_local() -> dict:
    """Carga el config local (PII). Devuelve {} si no existe."""
    path = _local_config_path()
    if not path.exists():
        return {}
    return tomllib.loads(path.read_text())


def own_jid() -> str:
    """JID propio para la nota personal ('message yourself')."""
    return load_local().get("own_jid", "")


def family_map() -> str:
    """Mapa familiar inyectado al classifier (a quién aplica cada cosa)."""
    return load_local().get("family_map", "")


def seed_channel_defs() -> list[dict]:
    """Definiciones de canales seed (kind/ext_id/name/tier) del config local."""
    return load_local().get("channels", [])


def gmail_account_index() -> str:
    """Índice de cuenta de Gmail para las URLs de los reminders (.../mail/u/<n>/)."""
    return str(load_local().get("gmail_account_index", "0"))


def private_contacts() -> list[str]:
    """Whitelist de nombres de contactos cuyos DMs privados se recolectan."""
    return load_local().get("private_contacts", [])


def people_map() -> str:
    """Mapa de relaciones (gente del colegio, etc.) inyectado al classifier."""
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

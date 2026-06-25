#!/usr/bin/env bash
# Cadencia del work-track de Alfredo: corre `alfredo work run` (Slack -> classifier -> store).
# Lo invocan dos LaunchAgents:
#   com.ramiroaraujo.alfredo-work        (recurrente 09/13/17/20)  -> sin args (incremental)
#   com.ramiroaraujo.alfredo-work-broad  (07:00 1x/dia)            -> --broad (re-lee 7d)
# Pasa "$@" al CLI, asi el mismo wrapper sirve para ambos.
set -uo pipefail

# launchd arranca con PATH minimo; el pipeline llama claude por subprocess (/opt/homebrew/bin).
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# El token de Slack NO vive en el repo ni en el plist. Se carga de un archivo del
# usuario (chmod 600) que exporta SLACK_BOT_TOKEN; launchd no hereda el env de la shell.
SECRETS="$HOME/.alfredo/work.env"
[ -f "$SECRETS" ] && source "$SECRETS"

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
PY="$ALFREDO_DIR/.venv/bin/python"
LOG="$HOME/.alfredo/work-cron.log"
LOCKDIR="$HOME/.alfredo/work-cron.lock.d"

# Lock portable (macOS no trae flock): mkdir es atomico. Evita que la corrida broad
# larga choque con una recurrente. Caveat: un kill -9 deja el lock; el trap cubre
# salidas normales y SIGTERM (lo que manda launchd al descargar el agente).
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "[alfredo-work $(date -u +%FT%TZ)] otra corrida en progreso, salteando" >>"$LOG"
  exit 0
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

cd "$ALFREDO_DIR" || exit 1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* start" >>"$LOG"
"$PY" -m alfredo work run "$@" >>"$LOG" 2>&1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* done (exit $?)" >>"$LOG"

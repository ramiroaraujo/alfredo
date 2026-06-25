#!/usr/bin/env bash
# Cadencia de Alfredo: sync de WhatsApp y, al terminar, corrida del pipeline.
# Lo invoca el LaunchAgent com.ramiroaraujo.wacli-sync a las 13:00 y 21:00.
set -uo pipefail

# launchd arranca con un PATH mínimo. El pipeline llama por subprocess a
# wacli/claude/reminders (/opt/homebrew/bin) y gws-personal (~/.local/bin),
# así que hay que exponerlos explícitamente.
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
PY="$ALFREDO_DIR/.venv/bin/python"
LOG="$HOME/.wacli/sync-cron.log"

echo "[alfredo-cron $(date -u +%FT%TZ)] sync start" >>"$LOG"
/opt/homebrew/bin/wacli sync --once --idle-exit 20s --max-reconnect 3m >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] sync done, running alfredo" >>"$LOG"

cd "$ALFREDO_DIR" || exit 1
"$PY" -m alfredo run >>"$LOG" 2>&1
echo "[alfredo-cron $(date -u +%FT%TZ)] alfredo done (exit $?)" >>"$LOG"

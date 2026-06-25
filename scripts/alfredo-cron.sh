#!/usr/bin/env bash
# Alfredo cadence: sync WhatsApp and, once done, run the pipeline.
# Invoked by the LaunchAgent com.ramiroaraujo.wacli-sync at 13:00 and 21:00.
set -uo pipefail

# launchd starts with a minimal PATH. The pipeline shells out to
# wacli/claude/reminders (/opt/homebrew/bin) and gws-personal (~/.local/bin),
# so we must expose them explicitly.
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

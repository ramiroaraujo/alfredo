#!/usr/bin/env bash
# Alfredo work-track cadence: runs `alfredo work run` (Slack -> classifier -> store).
# Invoked by two LaunchAgents:
#   com.ramiroaraujo.alfredo-work        (recurring 09/13/17/20)  -> no args (incremental)
#   com.ramiroaraujo.alfredo-work-broad  (07:00 1x/day)           -> --broad (re-reads 7d)
# Passes "$@" to the CLI, so the same wrapper serves both.
set -uo pipefail

# launchd starts with a minimal PATH; the pipeline shells out to claude (/opt/homebrew/bin).
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# The Slack token lives NEITHER in the repo nor the plist. It's loaded from a
# user file (chmod 600) that exports SLACK_BOT_TOKEN; launchd does not inherit the shell env.
SECRETS="$HOME/.alfredo/work.env"
[ -f "$SECRETS" ] && source "$SECRETS"

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
PY="$ALFREDO_DIR/.venv/bin/python"
LOG="$HOME/.alfredo/work-cron.log"
LOCKDIR="$HOME/.alfredo/work-cron.lock.d"

# Portable lock (macOS has no flock): mkdir is atomic. Prevents the long broad
# run from colliding with a recurring one. Caveat: a kill -9 leaves the lock; the trap
# covers normal exits and SIGTERM (what launchd sends when unloading the agent).
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "[alfredo-work $(date -u +%FT%TZ)] another run in progress, skipping" >>"$LOG"
  exit 0
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

cd "$ALFREDO_DIR" || exit 1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* start" >>"$LOG"
"$PY" -m alfredo work run "$@" >>"$LOG" 2>&1
echo "[alfredo-work $(date -u +%FT%TZ)] work run $* done (exit $?)" >>"$LOG"

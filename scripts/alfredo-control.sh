#!/usr/bin/env bash
# Alfredo control channel: runs the WhatsApp self-chat control daemon
# (`alfredo control run`) as a long-running process.
# Invoked by the LaunchAgent com.ramiroaraujo.alfredo-control (KeepAlive, RunAtLoad).
# Unlike the cron wrappers this does NOT exit — it `exec`s the daemon so launchd
# tracks the daemon directly and can restart it (KeepAlive) if it dies.
set -uo pipefail

# launchd starts with a minimal PATH. The daemon shells out to
# wacli/claude (/opt/homebrew/bin) and gws-personal (~/.local/bin),
# so we must expose them explicitly.
export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# Optional secrets (chmod 600, NOT committed). launchd does not inherit the
# shell env; source the file if present. Mirrors scripts/alfredo-work-cron.sh.
SECRETS="$HOME/.alfredo/work.env"
[ -f "$SECRETS" ] && source "$SECRETS"

ALFREDO_DIR="/Users/ramiroaraujo/Development/alfredo"
PY="$ALFREDO_DIR/.venv/bin/python"

cd "$ALFREDO_DIR" || exit 1

# exec so launchd supervises the daemon PID directly (KeepAlive restarts it).
exec "$PY" -m alfredo control run

"""Control daemon: poll the self-chat, dispatch prefixed commands to a Claude turn."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

from alfredo import config
from alfredo.control import runner, state, whatsapp_io
from alfredo.shell import ShellError, run_cmd
from alfredo.sources.base import Runner

# Prefixes of our own outbound messages — never treated as commands.
_OWN_PREFIXES = ("⚠️", "⏳", "📋", "✅", "❌", "🔄", "ℹ️", "❓")


def strip_prefix(text: str, prefix: str) -> str:
    return text[len(prefix):].strip()


def select_commands(msgs: list[dict], *, last_msg_id: str | None, prefix: str) -> list[dict]:
    """Messages that are commands: FromMe, prefixed, not our own markers, not the
    inclusive-boundary repeat of the last processed message."""
    out = []
    for m in msgs:
        if m.get("MsgID") == last_msg_id:
            continue
        if not m.get("FromMe"):
            continue
        text = (m.get("Text") or m.get("DisplayText") or "")
        if text.startswith(_OWN_PREFIXES):
            continue
        if text.startswith(prefix):
            out.append(m)
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def handle_command(text: str, *, run: Runner, now: str, send) -> None:
    """Dispatch one command (already prefix-stripped). Built-ins handled locally;
    everything else is a Claude turn. Sends the (capped) reply via `send`."""
    body = text.strip()
    if body == "/reset":
        state.reset_session()
        send("🔄 hilo nuevo")
        return
    if body == "/status":
        sid = state.read_session()
        send(f"ℹ️ sesión={'activa' if sid else 'nueva'} · cwd={config.control_working_dir()}")
        return
    if body.startswith("/"):
        send("❓ comandos: /reset · /status  (o escribí una consulta normal)")
        return
    if config.control_ack():
        send("⏳ trabajando…")
    reply = runner.run_turn(body, run=run, now=now)
    send(reply[:config.control_reply_cap()])


def poll_once(*, run: Runner = run_cmd, now: str | None = None, send=whatsapp_io.send_self) -> int:
    """One sync → list → dispatch cycle. Returns number of commands handled."""
    now = now or _now_iso()
    # Best-effort store sync; don't abort the poll if it hiccups.
    try:
        run([config.WACLI_BIN, "sync", "--once", "--idle-exit", "20s", "--max-reconnect", "3m"])
    except ShellError as e:
        print(f"control: wacli sync failed: {e}", file=sys.stderr)

    last_ts, last_id = state.read_cursor()
    if last_ts is None:
        # First-ever start (or a cursor that read back empty — see corruption
        # tolerance in state.read_cursor): seed the cursor to `now` so historical
        # self-chat is NOT reprocessed (spec §5.1). Dispatch nothing this cycle;
        # real commands arrive strictly after `now` (wacli `--after` is exclusive).
        state.write_cursor(now, "")
        return 0
    msgs = whatsapp_io.list_self_messages(last_ts, run=run)
    commands = select_commands(msgs, last_msg_id=last_id, prefix=config.control_prefix())
    for m in commands:
        # At-most-once: advance the cursor past this command BEFORE running it.
        state.write_cursor(m["Timestamp"], m["MsgID"])
        text = strip_prefix(m.get("Text") or m.get("DisplayText") or "", config.control_prefix())
        try:
            handle_command(text, run=run, now=now, send=send)
        except Exception as e:   # never let one bad command kill the daemon
            print(f"control: command failed: {e}", file=sys.stderr)
            send(f"❌ error interno: {str(e)[:300]}")
    # Advance past trailing non-command messages so they aren't re-listed forever.
    if msgs:
        # Known limitation (spec §9.4): `--after` is exclusive at whole-second
        # granularity, so a command sharing this last message's whole second and
        # arriving after it can be missed (fails safe — missed, not double-run).
        state.write_cursor(msgs[-1]["Timestamp"], msgs[-1]["MsgID"])
    return len(commands)


def run() -> int:
    if not config.control_enabled():
        print("control: disabled (set [control] enabled=true in alfredo.local.toml)",
              file=sys.stderr)
        return 1
    interval = config.control_poll_interval()
    print(f"control: daemon up, polling every {interval}s", file=sys.stderr)
    while True:
        try:
            poll_once()
        except Exception as e:   # keep the loop alive; launchd also restarts us
            print(f"control: poll failed: {e}", file=sys.stderr)
        time.sleep(interval)

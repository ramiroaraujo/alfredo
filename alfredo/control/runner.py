"""Run one turn of the persistent control Claude session (headless, session-resuming)."""
from __future__ import annotations

import json
import sys

from alfredo import config
from alfredo.control import state
from alfredo.shell import ShellError, run_cmd
from alfredo.sources.base import Runner

PERMISSION_TOOL = "mcp__alfredo_perm__confirm"
# Pin our own permission surface. WITHOUT this, the user's global ~/.claude/settings.json
# (defaultMode:auto + a large allow list) auto-approves destructive tools and BYPASSES
# --permission-prompt-tool entirely — the confirm gate never fires (Task 1 spike §9.2).
# --strict-mcp-config prevents other configured MCP servers from loading into the turn.
ISOLATED_SETTINGS = '{"permissions":{"defaultMode":"default","allow":[]}}'
_TURN_TIMEOUT = 1800   # a turn may edit code + run tests + await confirmations


def build_mcp_config() -> str:
    """Register the permission server on the current interpreter (so `mcp` + `alfredo`
    are importable in the spawned server)."""
    return json.dumps({"mcpServers": {"alfredo_perm": {
        "type": "stdio", "command": sys.executable,
        "args": ["-m", "alfredo.control.permission_server"]}}})


def build_args(prompt: str, *, session_id: str | None, model: str,
               allowed_tools: list[str], mcp_config: str) -> list[str]:
    args = [config.CLAUDE_BIN, "-p", prompt,
            "--output-format", "json",
            "--model", model,
            "--settings", ISOLATED_SETTINGS,
            "--mcp-config", mcp_config,
            "--strict-mcp-config",
            "--permission-prompt-tool", PERMISSION_TOOL,
            "--allowedTools", ",".join(allowed_tools)]
    if session_id:
        args += ["--resume", session_id]
    return args


def _parse_envelope(raw: str) -> tuple[str, str | None, bool]:
    env = json.loads(raw)
    result = env.get("result")
    if not isinstance(result, str):
        result = json.dumps(result)
    return (result, env.get("session_id"), bool(env.get("is_error")))


def run_turn(prompt: str, *, run: Runner = run_cmd, now: str) -> str:
    session_id = state.read_session()
    args = build_args(prompt, session_id=session_id, model=config.control_model(),
                      allowed_tools=config.control_allowed_tools(),
                      mcp_config=build_mcp_config())
    try:
        raw = run(args, strip_anthropic_key=True, timeout=_TURN_TIMEOUT,
                  cwd=config.control_working_dir())
    except ShellError as e:
        return f"❌ claude falló: {str(e)[:500]}"
    result, new_sid, is_error = _parse_envelope(raw)
    if new_sid:
        state.write_session(new_sid, now=now)
    if is_error:
        return f"❌ error: {result[:500]}"
    return result

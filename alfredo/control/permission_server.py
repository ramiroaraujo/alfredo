"""stdio MCP server exposing the `confirm` permission-prompt tool (destructive-op gate)."""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from mcp.server.fastmcp import FastMCP

from alfredo import config
from alfredo.control import permission, whatsapp_io

mcp = FastMCP("alfredo_perm")

# Prefixes of our own outbound (daemon + this server) messages — never an answer.
_OWN_PREFIXES = ("⚠️", "⏳", "📋", "✅", "❌", "🔄", "ℹ️", "❓")
_ANCHOR_BUFFER_SECS = 30   # list-window start (now-buffer): comfortably before the confirm send


def _make_poll(confirm_msg_id: str | None) -> Callable[[], dict | None]:
    """Return a poll() yielding the next inbound answer that appears strictly AFTER
    our confirm message (identified by `confirm_msg_id`), skipping our own outbound
    markers. Returns None until such a message exists.

    The list window is anchored ONCE here (now minus a small buffer) so it stays fixed
    across poll() calls and always includes the confirm. `--after` is EXCLUSIVE at
    whole-second granularity (Task 1 §9.4), so we dedup by walking forward to the
    confirm MsgID rather than trusting a second-granularity timestamp cursor."""
    anchor = (datetime.now(timezone.utc) - timedelta(seconds=_ANCHOR_BUFFER_SECS)
              ).strftime("%Y-%m-%dT%H:%M:%SZ")

    def poll() -> dict | None:
        seen_confirm = confirm_msg_id is None   # no id → fall back to prefix-skip only
        for m in whatsapp_io.list_self_messages(anchor):
            if not seen_confirm:
                if m.get("MsgID") == confirm_msg_id:
                    seen_confirm = True
                continue
            text = (m.get("Text") or m.get("DisplayText") or "").strip()
            if not text or text.startswith(_OWN_PREFIXES):
                continue
            return m
        return None
    return poll


def confirm_impl(tool_name: str, tool_input: dict) -> str:
    decision = permission.decide(
        tool_name, tool_input,
        send=whatsapp_io.send_self,      # returns the confirm's MsgID
        make_poll=_make_poll,            # anchored on that MsgID
        sleep=time.sleep,
        now=time.monotonic,
        timeout=config.control_confirm_timeout())
    return json.dumps(decision)


# NOTE: Claude's --permission-prompt-tool calls this with a FIXED payload — the params
# MUST be named exactly `tool_name` and `input` (Task 1 §9.1). `input` shadows the
# builtin locally; that's intentional. `structured_output=False` is MANDATORY — a plain
# typed `-> str` return otherwise makes FastMCP emit structured content the CLI rejects
# ("Expected a single text block…", Task 1 §9.1).
@mcp.tool(structured_output=False)
def confirm(tool_name: str, input: dict) -> str:
    """Permission-prompt tool: confirm a destructive tool over WhatsApp."""
    return confirm_impl(tool_name, input)


if __name__ == "__main__":
    mcp.run()

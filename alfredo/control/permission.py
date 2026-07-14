"""Pure decision logic for the destructive-tool confirmation gate."""
from __future__ import annotations

from collections.abc import Callable

_AFFIRMATIVE = {"sí", "si", "ok", "dale", "yes", "s", "y"}
_POLL_INTERVAL = 2.0


def summarize(tool_name: str, tool_input: dict) -> str:
    if tool_name in ("Write", "Edit", "NotebookEdit"):
        target = tool_input.get("file_path") or tool_input.get("path") or "?"
        return f"✍️ {tool_name} `{target}`"
    if tool_name == "Bash":
        cmd = (tool_input.get("command") or "").strip()
        return f"⚙️ correr `{cmd[:200]}`"
    return f"🔧 {tool_name} {str(tool_input)[:200]}"


def is_yes(text: str) -> bool:
    return text.strip().lower() in _AFFIRMATIVE


def decide(tool_name: str, tool_input: dict, *,
           send: Callable[[str], str | None],
           make_poll: Callable[[str | None], Callable[[], dict | None]],
           sleep: Callable[[float], None],
           now: Callable[[], float],
           timeout: int) -> dict:
    confirm_id = send(f"⚠️ {summarize(tool_name, tool_input)} — respondé `sí` / `no`")
    poll = make_poll(confirm_id)
    deadline = now() + timeout
    while now() < deadline:
        msg = poll()
        if msg is not None:
            text = msg.get("Text") or msg.get("DisplayText") or ""
            if is_yes(text):
                return {"behavior": "allow", "updatedInput": tool_input}
            return {"behavior": "deny", "message": f"denegado por el usuario: {text[:100]}"}
        sleep(_POLL_INTERVAL)
    return {"behavior": "deny", "message": "timeout: sin confirmación"}
